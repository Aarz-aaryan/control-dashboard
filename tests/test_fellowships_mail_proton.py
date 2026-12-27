"""The read-only Proton adapter behind the Fellowships intake (ticket #10).

The adapter is exercised through a fake mailbox that mirrors the read surface of
ProtonLite. The suite stays runnable under a plain interpreter while a passing
test still proves every call the adapter makes.

No test opens a session, reads a real mailbox, or commits a credential.
"""
import contextlib
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from unittest.mock import patch

import fellowships
import fellowships_api
import fellowships_mail
import fellowships_mail_proton
import fellowships_review
import fellowships_status

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "fellowships")
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
ARRIVED = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
EARLIER = datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 26, 10, 15, tzinfo=timezone.utc)
MARKED = "summer-2027-uk-lab"
RECEIVED = "2026-12-26T08:00:00+00:00"
LATER_STAMP = "2026-12-26T10:15:00+00:00"
NOW_STAMP = "2026-12-26T09:00:00+00:00"
THREAD = "https://mail.proton.me/u/0/all-mail/thread-1"
PROSE = "We have received your application for the Summer Research Fellowship 2027."


def stamp(moment):
    return moment.isoformat()


class Sender:
    """The display form ProtonLite hands back for a sender."""

    def __init__(self, address, name=""):
        self.address = address
        self.name = name

    def __str__(self):
        return self.name + " <" + self.address + ">" if self.name else self.address


class Summary:
    """The read-only fields ProtonLite gives a listed message."""

    def __init__(self, identifier, moment, subject="Application received",
                 sender="fellowships@research.example.org", name="", thread="thread-1"):
        self.id = identifier
        self.time = int(moment.timestamp())
        self.subject = subject
        self.sender = Sender(sender, name)
        self.conversation_id = thread


class Body:
    """The read-only fields ProtonLite gives a decrypted message."""

    def __init__(self, markup="", text=None):
        self.body = markup or PROSE
        self._text = PROSE if text is None else text

    @property
    def text(self):
        return self._text


class FakeProton:
    """A Proton mailbox with the read surface the adapter is allowed to use.

    Every mutation is recorded and then fails loudly, so a test that passes
    proves the adapter asked for nothing but a list and a read.
    """

    MUTATIONS = ("trash", "move", "mark_read", "mark_unread", "delete", "send",
                 "apply_label", "remove_label", "create_label", "update_label", "delete_label")

    def __init__(self, messages, bodies=None, unreadable=()):
        self.messages = sorted(messages, key=lambda summary: summary.time, reverse=True)
        self.bodies = bodies or {}
        self.unreadable = set(unreadable)
        self.listings = []
        self.reads = []
        self.mutations = []
        for name in self.MUTATIONS:
            setattr(self, name, self._recorder(name))

    def _recorder(self, name):
        def record(*args, **kwargs):
            self.mutations.append(name)
            raise AssertionError("the adapter must not call " + name)
        return record

    def _page(self, limit, page):
        start = page * limit
        return self.messages[start:start + limit]

    def list_messages(self, *, label="inbox", unread_only=False, limit=20, page=0,
                      keyword="", sender="", recipient="", subject="",
                      conversation_id="", has_attachments=False):
        self.listings.append({"label": label, "limit": limit, "page": page})
        return self._page(limit, page)

    def read_message(self, message_id, *, decrypt=True):
        self.reads.append(message_id)
        if message_id in self.unreadable:
            raise RuntimeError("could not decrypt " + message_id)
        return self.bodies.get(message_id) or Body()


class StuckProton(FakeProton):
    """A mailbox whose paging hands back the same page again."""

    def _page(self, limit, page):
        return self.messages[:limit]


class ProtonTestCase(unittest.TestCase):
    """A temporary data directory holding the shortlist fixtures."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fellowships-proton-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        for name in (fellowships.SOURCE_FILE, fellowships.PROFILE_FILE):
            shutil.copyfile(os.path.join(FIXTURES, name), os.path.join(self.dir, name))
        previous = os.environ.get(fellowships.DATA_DIR_ENV)
        os.environ[fellowships.DATA_DIR_ENV] = self.dir
        self.addCleanup(self._restore, previous)
        fellowships_api.invalidate()

    def tearDown(self):
        fellowships_api.invalidate()

    def _restore(self, previous):
        if previous is None:
            os.environ.pop(fellowships.DATA_DIR_ENV, None)
        else:
            os.environ[fellowships.DATA_DIR_ENV] = previous

    def payload(self):
        return fellowships_status.attach_status(fellowships.load_shortlist(now=NOW))

    def entry(self, identifier=MARKED):
        for bucket in ("open", "later"):
            for item in self.payload()[bucket]:
                if item["id"] == identifier:
                    return item
        raise AssertionError("no shortlist entry " + identifier)

    def checkpoint(self):
        return fellowships_mail.load_checkpoint(self.dir)

    def inbox(self, messages, **kwargs):
        client = FakeProton(messages, **kwargs)
        return client, fellowships_mail_proton.ProtonInbox(client)

    def run_cli(self, client, argv=()):
        out, err = StringIO(), StringIO()
        code = fellowships_mail_proton.main(
            ["--data-dir", self.dir] + list(argv),
            open_client=lambda session: client, now=NOW, out=out, err=err)
        return code, out.getvalue(), err.getvalue()


class IntakeMessageTest(ProtonTestCase):
    """The message shape the intake consumes."""

    def test_a_scanned_message_carries_what_the_intake_needs(self):
        client, adapter = self.inbox([Summary("m-1", ARRIVED)], bodies={
            "m-1": Body("<p>" + PROSE + "</p>", text=PROSE)})
        messages = adapter.fetch_messages(since=stamp(EARLIER))
        self.assertEqual(len(messages), 1)
        message = messages[0]
        self.assertEqual(sorted(message), ["body", "id", "link", "received_at", "sender", "subject"])
        self.assertEqual(message["id"], "m-1")
        self.assertEqual(message["received_at"], RECEIVED)
        self.assertEqual(message["sender"], "fellowships@research.example.org")
        self.assertEqual(message["subject"], "Application received")
        self.assertEqual(message["link"], THREAD)

    def test_the_body_reaches_the_intake_as_prose_not_markup(self):
        _client, adapter = self.inbox([Summary("m-1", ARRIVED)], bodies={
            "m-1": Body("<p>" + PROSE + "</p>", text=PROSE)})
        message = adapter.fetch_messages(since=stamp(EARLIER))[0]
        self.assertEqual(message["body"], PROSE)
        self.assertNotIn("<p>", message["body"])

    def test_a_display_name_sender_keeps_its_domain(self):
        _client, adapter = self.inbox([Summary(
            "m-1", ARRIVED, name="Fellowships Office")])
        message = adapter.fetch_messages(since=stamp(EARLIER))[0]
        self.assertEqual(message["sender"], "Fellowships Office <fellowships@research.example.org>")
        self.assertEqual(fellowships_mail._sender_domain(message["sender"]), "research.example.org")

    def test_a_message_without_a_thread_offers_no_link(self):
        _client, adapter = self.inbox([Summary("m-1", ARRIVED, thread="")])
        self.assertIsNone(adapter.fetch_messages(since=stamp(EARLIER))[0]["link"])

    def test_the_link_names_the_thread_on_the_https_origin(self):
        _client, adapter = self.inbox([Summary("m-1", ARRIVED, thread="thread/one")])
        link = adapter.fetch_messages(since=stamp(EARLIER))[0]["link"]
        self.assertTrue(link.startswith("https://mail.proton.me/"))
        self.assertTrue(link.endswith("/thread%2Fone"))

    def test_messages_come_back_oldest_first(self):
        _client, adapter = self.inbox([
            Summary("m-2", LATER), Summary("m-1", ARRIVED)])
        messages = adapter.fetch_messages(since=stamp(EARLIER))
        self.assertEqual([message["id"] for message in messages], ["m-1", "m-2"])

    def test_the_scan_never_mutates_the_mailbox(self):
        client, adapter = self.inbox([Summary("m-1", ARRIVED)])
        adapter.fetch_messages(since=stamp(EARLIER))
        self.assertEqual(client.mutations, [])
        self.assertEqual([listing["label"] for listing in client.listings], ["inbox"])
        self.assertEqual(client.reads, ["m-1"])

    def test_the_label_reaches_the_listing(self):
        client, _adapter = self.inbox([Summary("m-1", ARRIVED)])
        adapter = fellowships_mail_proton.ProtonInbox(client, label="all-mail")
        adapter.fetch_messages(since=stamp(EARLIER))
        self.assertEqual(client.listings[0]["label"], "all-mail")


class HistoryClient(FakeProton):
    def list_messages(self, *, label="inbox", limit=20, page=0, subject=""):
        if subject != "Summer Research Fellowship 2027":
            raise AssertionError("history must send the selected intake's subject filter")
        # Model a provider that returns one loose match as well as exact matches.
        return super().list_messages(label=label, limit=limit, page=page, subject=subject)


class HistoryTest(unittest.TestCase):
    def test_history_reads_only_selected_intake_matches_without_mutations(self):
        client = HistoryClient([
            Summary("other", LATER, "Summer Research Fellowship 2026"),
            Summary("reply", ARRIVED, "Re: Summer Research Fellowship 2027"),
            Summary("receipt", EARLIER, "Summer Research Fellowship 2027: Application received"),
        ], unreadable=("other",))
        adapter = fellowships_mail_proton.ProtonInbox(client, page_limit=2)

        rows = adapter.find_past_messages("Summer Research Fellowship 2027")

        self.assertEqual([row["id"] for row in rows], ["receipt", "reply"])
        self.assertEqual(rows[0]["link"], THREAD)
        self.assertEqual(client.mutations, [])


class CursorTest(ProtonTestCase):
    """What the adapter reads for a given checkpoint cursor."""

    def test_a_message_at_the_cursor_is_read_again_so_no_arrival_is_lost(self):
        client, adapter = self.inbox([
            Summary("m-3", LATER), Summary("m-2", ARRIVED),
            Summary("m-1", EARLIER)])
        messages = adapter.fetch_messages(since=RECEIVED)
        self.assertEqual([message["id"] for message in messages], ["m-2", "m-3"])
        self.assertEqual(client.reads, ["m-3", "m-2"])

    def test_a_cursor_that_is_not_a_timestamp_stops_the_scan(self):
        _client, adapter = self.inbox([Summary("m-1", ARRIVED)])
        with self.assertRaises(fellowships_mail_proton.ScanError):
            adapter.fetch_messages(since="yesterday")

    def test_a_first_read_without_a_cursor_stops_the_scan(self):
        client, adapter = self.inbox([Summary("m-1", ARRIVED)])
        with self.assertRaises(fellowships_mail_proton.ScanError) as raised:
            adapter.fetch_messages(since=None)
        self.assertIn("cursor", str(raised.exception))
        self.assertEqual(client.reads, [])


class ScanLimitTest(ProtonTestCase):
    """A scan that cannot see the whole span must not report success."""

    def test_a_short_page_ends_the_scan(self):
        client, _adapter = self.inbox([Summary("m-2", LATER), Summary("m-1", ARRIVED)])
        adapter = fellowships_mail_proton.ProtonInbox(client, page_limit=150)
        self.assertEqual(len(adapter.fetch_messages(since=stamp(EARLIER))), 2)
        self.assertEqual(len(client.listings), 1)

    def test_a_repeated_page_stops_the_scan(self):
        client = StuckProton([Summary("m-2", LATER), Summary("m-1", ARRIVED)])
        adapter = fellowships_mail_proton.ProtonInbox(client, page_limit=2)
        with self.assertRaises(fellowships_mail_proton.ScanError) as raised:
            adapter.fetch_messages(since=stamp(EARLIER))
        self.assertIn("repeated", str(raised.exception))

    def test_the_page_cap_stops_the_scan(self):
        land = [Summary("m-" + str(index), EARLIER + timedelta(minutes=index)) for index in range(6)]
        client, _adapter = self.inbox(land)
        adapter = fellowships_mail_proton.ProtonInbox(client, page_limit=2, page_cap=2)
        with self.assertRaises(fellowships_mail_proton.ScanError) as raised:
            adapter.fetch_messages(since=stamp(EARLIER - timedelta(days=1)))
        self.assertIn("incomplete", str(raised.exception))

    def test_an_unreadable_body_stops_the_scan(self):
        client = FakeProton([Summary("m-1", ARRIVED)], unreadable=["m-1"])
        adapter = fellowships_mail_proton.ProtonInbox(client)
        with self.assertRaises(fellowships_mail_proton.ScanError) as raised:
            adapter.fetch_messages(since=stamp(EARLIER))
        self.assertIn("m-1", str(raised.exception))


class IntakeBoundaryTest(ProtonTestCase):
    """The adapter and run_intake together, through the real status seam."""

    def test_a_failed_scan_leaves_the_cursor_where_it_was(self):
        fellowships_mail.seed_checkpoint(EARLIER.isoformat(), "m-1", self.dir)
        before = self.checkpoint()
        client = FakeProton([Summary("m-2", ARRIVED), Summary("m-1", EARLIER)],
                            unreadable=["m-2"])
        with self.assertRaises(fellowships_mail_proton.ScanError):
            fellowships_mail.run_intake(
                fellowships_mail_proton.ProtonInbox(client), data_dir=self.dir, now=NOW)
        self.assertEqual(self.checkpoint(), before)
        self.assertEqual(self.entry()["application"]["status"], "not_applied")

    def test_an_unseeded_intake_stops_before_reading(self):
        client = FakeProton([])
        with self.assertRaises(fellowships_mail_proton.ScanError):
            fellowships_mail.run_intake(
                fellowships_mail_proton.ProtonInbox(client), data_dir=self.dir, now=NOW)
        self.assertFalse(os.path.exists(fellowships_mail.checkpoint_path(self.dir)))

    def test_a_blank_anchor_message_is_still_rejected(self):
        with self.assertRaises(ValueError):
            fellowships_mail.seed_checkpoint(NOW.isoformat(), " ", self.dir)
        with self.assertRaises(ValueError):
            fellowships_mail.seed_checkpoint(" ", None, self.dir)

    def test_a_receipt_from_the_adapter_marks_the_application_applied(self):
        fellowships_mail.seed_checkpoint(EARLIER.isoformat(), "m-1", self.dir)
        client = FakeProton([Summary("m-2", ARRIVED)])
        report = fellowships_mail.run_intake(
            fellowships_mail_proton.ProtonInbox(client), data_dir=self.dir, now=NOW)
        self.assertEqual(report["results"], [
            {"message_id": "m-2", "outcome": "applied", "opportunities": [MARKED]}])
        application = self.entry()["application"]
        self.assertEqual(application["status"], "applied")
        self.assertEqual(application["source"], "email")
        self.assertEqual(application["receipt"],
                         {"message_id": "m-2", "link": THREAD, "received_at": RECEIVED})
        self.assertEqual(self.checkpoint()["cursor"], RECEIVED)


class CommandTest(ProtonTestCase):
    """The one-shot command an operator schedules."""

    def test_the_first_run_takes_the_newest_arrival_and_changes_nothing(self):
        client = FakeProton([Summary("m-1", ARRIVED), Summary("m-0", EARLIER)])
        code, out, err = self.run_cli(client)
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertTrue(report["seeded"])
        self.assertEqual(report["cursor"], RECEIVED)
        self.assertEqual(report["results"], [])
        self.assertEqual(client.reads, [])
        checkpoint = self.checkpoint()
        self.assertEqual(checkpoint["cursor"], RECEIVED)
        self.assertEqual(checkpoint["messages"]["m-1"],
                         {"received_at": RECEIVED, "outcome": "skipped"})
        self.assertEqual(fellowships_status.load_status(self.dir), {})

    def test_bootstrap_skips_all_known_ids_in_the_anchor_second(self):
        older_ids = [f"old-tie-{index}" for index in range(fellowships_mail_proton.PAGE_LIMIT + 1)]
        client = FakeProton([Summary(identifier, ARRIVED) for identifier in older_ids],
                            unreadable=older_ids)
        self.assertEqual(self.run_cli(client)[0], 0)
        self.assertEqual(client.reads, [])
        client.messages[:0] = [Summary("newer", LATER), Summary("new-tie", ARRIVED)]
        code, report, _ = self.run_cli(client)
        self.assertEqual(code, 0)
        self.assertEqual([row["message_id"] for row in json.loads(report)["results"]],
                         ["new-tie", "newer"])
        self.assertEqual(client.reads, ["newer", "new-tie"])

    def test_the_next_run_checks_only_mail_that_arrived_later(self):
        client = FakeProton([Summary("m-1", ARRIVED)])
        self.assertEqual(self.run_cli(client)[0], 0)
        client.messages = [Summary("m-2", LATER), Summary("m-1", ARRIVED)]
        code, out, err = self.run_cli(client)
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertFalse(report["seeded"])
        self.assertEqual([row["message_id"] for row in report["results"]], ["m-2"])
        self.assertEqual(report["results"][0]["outcome"], "applied")
        self.assertEqual(self.checkpoint()["cursor"], LATER_STAMP)
        self.assertEqual(self.entry()["application"]["status"], "applied")

    def test_a_run_that_saw_nothing_new_keeps_the_cursor(self):
        client = FakeProton([Summary("m-1", ARRIVED)])
        self.assertEqual(self.run_cli(client)[0], 0)
        before = self.checkpoint()
        code, out, _err = self.run_cli(client)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["results"], [])
        self.assertEqual(self.checkpoint(), before)

    def test_an_empty_first_poll_records_a_start_watermark(self):
        client = FakeProton([])
        code, out, err = self.run_cli(client)
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertTrue(report["seeded"])
        self.assertEqual(report["cursor"], NOW_STAMP)
        self.assertEqual(report["results"], [])
        self.assertEqual(self.checkpoint(), {"cursor": NOW_STAMP, "messages": {}})
        self.assertEqual(fellowships_status.load_status(self.dir), {})

    def test_the_first_arrival_after_an_empty_poll_is_read(self):
        client = FakeProton([])
        self.assertEqual(self.run_cli(client)[0], 0)
        client.messages = [Summary("m-1", LATER)]
        code, out, err = self.run_cli(client)
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertFalse(report["seeded"])
        self.assertEqual([row["message_id"] for row in report["results"]], ["m-1"])
        self.assertEqual(report["results"][0]["outcome"], "applied")
        self.assertEqual(self.checkpoint()["cursor"], LATER_STAMP)
        self.assertEqual(self.entry()["application"]["status"], "applied")

    def test_an_arrival_in_the_watermark_second_is_read(self):
        client = FakeProton([])
        self.assertEqual(self.run_cli(client)[0], 0)
        client.messages = [Summary("m-1", NOW)]
        code, out, _err = self.run_cli(client)
        self.assertEqual(code, 0)
        self.assertEqual([row["message_id"] for row in json.loads(out)["results"]], ["m-1"])

    def test_mistral_fallback_is_opt_in_and_sends_only_redacted_text(self):
        self.run_cli(FakeProton([]))
        bodies = {name: Body(text=("Dear Priya,\nThe panel has an update. "
                                  "Contact priya@private.example or visit https://private.example/123456.\n"
                                  "Best regards,\nPriya Raman\n\nOn Tuesday, someone wrote:\n> Quoted private text."))
                  for name in ("unclear-local", "unclear-opt-in")}
        local = Summary("unclear-local", LATER, subject="Your application")
        remote = Summary("unclear-opt-in", LATER + timedelta(seconds=1), subject="Your application")
        response = {"choices": [{"message": {"content": '{"outcome":"interview"}'}}]}
        with patch.dict(os.environ, {"MISTRAL_API_KEY": "fake-mistral-token"}), \
                patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(response).encode())) as provider:
            self.assertEqual(self.run_cli(FakeProton([local], bodies))[0], 0)
            provider.assert_not_called()
            code, _, err = self.run_cli(FakeProton([local, remote], bodies), ["--mistral-fallback"])
        self.assertEqual((code, err), (0, ""))
        provider.assert_called_once()
        request = provider.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.mistral.ai/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer fake-mistral-token")
        payload = request.data.decode()
        self.assertIn("The panel has an update", payload)
        for private in ("Priya", "private.example", "123456", "unclear-opt-in", "thread-1",
                        "Quoted private text", "research.example.org", MARKED):
            self.assertNotIn(private, payload)
        reviews = {row["message_id"]: row for row in fellowships_review.pending(self.dir)}
        self.assertNotIn("suggestion", reviews["unclear-local"])
        self.assertEqual(reviews["unclear-opt-in"]["suggestion"], "interview")
        self.assertEqual(self.entry()["application"]["status"], "not_applied")

    def test_the_global_backfill_option_is_gone(self):
        client = FakeProton([Summary("m-1", ARRIVED)])
        with contextlib.redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit) as raised:
                self.run_cli(client, ["--backfill"])
        self.assertEqual(raised.exception.code, 2)
        with self.assertRaises(TypeError):
            fellowships_mail_proton.ProtonInbox(client, backfill=True)

    def test_a_scan_that_fails_exits_without_touching_the_checkpoint(self):
        fellowships_mail.seed_checkpoint(EARLIER.isoformat(), "m-1", self.dir)
        before = self.checkpoint()
        client = FakeProton([Summary("m-2", ARRIVED), Summary("m-1", EARLIER)],
                            unreadable=["m-2"])
        code, out, err = self.run_cli(client)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("m-2", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.checkpoint(), before)

    def test_the_label_and_session_come_from_the_environment(self):
        client = FakeProton([Summary("m-1", ARRIVED)])
        previous = {name: os.environ.get(name) for name in
                    (fellowships_mail_proton.LABEL_ENV, fellowships_mail_proton.SESSION_ENV)}
        os.environ[fellowships_mail_proton.LABEL_ENV] = "all-mail"
        os.environ[fellowships_mail_proton.SESSION_ENV] = "/tmp/session.json"
        self.addCleanup(self._restore_env, previous)
        seen = {}

        def opener(session):
            seen["session"] = session
            return client

        code = fellowships_mail_proton.main(
            ["--data-dir", self.dir], open_client=opener, out=StringIO(), err=StringIO())
        self.assertEqual(code, 0)
        self.assertEqual(seen["session"], "/tmp/session.json")
        self.assertEqual(client.listings[0]["label"], "all-mail")

    def _restore_env(self, previous):
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
