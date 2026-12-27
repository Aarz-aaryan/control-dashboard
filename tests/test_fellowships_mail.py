"""Email receipts for Fellowships applications (ticket #10).

A read-only mailbox adapter is injected into the intake. Only messages that
arrive after the last check are read, and only an explicit receipt from the
opportunity's own mail domain changes a status. Everything the operator sees is
read back through the same status seam the tab renders.
"""
import importlib
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timezone
from functools import partial
from http.server import ThreadingHTTPServer

import dashboard_server
import fellowships
import fellowships_api
import fellowships_mail
import fellowships_status

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "fellowships")
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc)
MARKED = "summer-2027-uk-lab"
EUROPE = "summer-2027-eu-institute"
AUTUMN = "autumn-2027-institute"
ROLLING = "rolling-2028-programme"
UNSET = {"status": "not_applied", "source": None, "updated_at": None}
RECEIVED = "2026-12-26T08:00:00+00:00"
LINK = "https://mail.proton.me/u/0/all-mail/m-1"


def receipt(message_id="m-1", sender="research.example.org", received_at=RECEIVED,
            subject="Application received", link=LINK):
    return {
        "id": message_id,
        "received_at": received_at,
        "sender": "fellowships@" + sender,
        "subject": subject,
        "body": "We have received your application for the Summer Research Fellowship 2027.",
        "link": link,
    }


def reply(message_id="m-1", sender="research.example.org", received_at=RECEIVED,
          subject="Your application — Summer Research Fellowship 2027", body="", link=LINK):
    return {
        "id": message_id,
        "received_at": received_at,
        "sender": "fellowships@" + sender,
        "subject": subject,
        "body": body,
        "link": link,
    }


class ReadOnlyInbox:
    """A mailbox the intake may only read.

    Every mutating call is recorded and then fails loudly, so a test that
    passes proves the intake never asked for one.
    """

    MUTATIONS = ("trash", "move", "mark_read", "mark_unread", "delete", "send", "label")

    def __init__(self, messages):
        self.messages = list(messages)
        self.since = []
        self.mutations = []
        for name in self.MUTATIONS:
            setattr(self, name, self._recorder(name))

    def _recorder(self, name):
        def record(*args, **kwargs):
            self.mutations.append(name)
            raise AssertionError("the intake must not call " + name)
        return record

    def fetch_messages(self, since=None):
        self.since.append(since)
        return [m for m in self.messages if since is None or m["received_at"] > since]


class ReplayingInbox(ReadOnlyInbox):
    """A mailbox that redelivers every message, as a retried or rewound read can."""

    def fetch_messages(self, since=None):
        self.since.append(since)
        return list(self.messages)


class MailTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fellowships-mail-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        for name in (fellowships.SOURCE_FILE, fellowships.PROFILE_FILE):
            shutil.copyfile(os.path.join(FIXTURES, name), os.path.join(self.dir, name))
        previous = os.environ.get(fellowships.DATA_DIR_ENV)
        os.environ[fellowships.DATA_DIR_ENV] = self.dir
        self.addCleanup(self._restore_env, previous)
        fellowships_api.invalidate()

    def tearDown(self):
        fellowships_api.invalidate()

    @staticmethod
    def _restore_env(previous):
        if previous is None:
            os.environ.pop(fellowships.DATA_DIR_ENV, None)
        else:
            os.environ[fellowships.DATA_DIR_ENV] = previous

    def payload(self, now=NOW):
        return fellowships_status.attach_status(fellowships.load_shortlist(now=now))

    def entry(self, payload, identifier=MARKED):
        for bucket in ("open", "later"):
            for item in payload[bucket]:
                if item["id"] == identifier:
                    return item
        raise AssertionError(identifier + " is not in the visible shortlist")

    def outcomes(self, report):
        return [result["outcome"] for result in report["results"]]


class ExplicitReceiptTests(MailTestCase):
    def test_an_explicit_receipt_marks_the_application_applied(self):
        inbox = ReadOnlyInbox([receipt()])

        report = fellowships_mail.run_intake(inbox, now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "applied",
            "opportunities": [MARKED],
        }])
        self.assertEqual(self.entry(self.payload())["application"], {
            "status": "applied",
            "source": "email",
            "updated_at": NOW.isoformat(),
            "receipt": {"message_id": "m-1", "link": LINK, "received_at": RECEIVED},
        })

    def test_domain_alone_holds_even_a_single_plausible_intake(self):
        message = receipt()
        message["body"] = "We have received your application."
        report = fellowships_mail.run_intake(ReadOnlyInbox([message]), now=NOW)
        self.assertEqual(self.outcomes(report), ["ambiguous"])
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_overlapping_rounds_on_one_host_do_not_resolve_by_subtitle(self):
        path = os.path.join(self.dir, fellowships.SOURCE_FILE)
        with open(path, encoding="utf-8") as handle:
            source = json.load(handle)
        first = source["opportunities"][0]
        first["title"] += ": Laboratory track"
        source["opportunities"].append({**first, "id": "alternate-track",
            "title": "Summer Research Fellowship 2027: Field track"})
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(source, handle)
        message = receipt(subject=first["title"])
        report = fellowships_mail.run_intake(ReadOnlyInbox([message]), now=NOW)
        self.assertEqual(self.outcomes(report), ["ambiguous"])
        self.assertEqual(set(report["results"][0]["opportunities"]), {MARKED, "alternate-track"})

    def test_a_reply_can_name_a_tracked_closed_round_on_a_shared_host(self):
        closed_id = "closed-round-2026"
        fellowships_status.set_status(closed_id, fellowships_status.APPLIED,
                                      now=datetime(2026, 11, 1, tzinfo=timezone.utc))
        message = reply(subject="Summer Research Fellowship 2026", body=REPLY["offer"])
        report = fellowships_mail.run_intake(ReadOnlyInbox([message]), now=NOW)
        self.assertEqual(self.outcomes(report), ["replied"])
        self.assertEqual(report["results"][0]["opportunities"], [closed_id])
        self.assertEqual(self.payload()["closed"][0]["application"]["outcome"], "offer")
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_a_message_from_an_unrelated_sender_changes_nothing(self):
        report = fellowships_mail.run_intake(
            ReadOnlyInbox([receipt(sender="unrelated.example")]), now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "unmatched",
            "opportunities": [],
        }])
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_a_receipt_from_a_shared_relay_is_left_for_review(self):
        report = fellowships_mail.run_intake(
            ReadOnlyInbox([receipt(sender="example.org")]), now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "ambiguous",
            "opportunities": [MARKED, EUROPE, AUTUMN, ROLLING],
        }])
        for item in self.payload()["open"] + self.payload()["later"]:
            self.assertEqual(item["application"], UNSET)

    def test_a_display_name_sender_still_names_its_domain(self):
        message = receipt()
        message["sender"] = "Fellowships Office <fellowships@research.example.org>"

        report = fellowships_mail.run_intake(ReadOnlyInbox([message]), now=NOW)

        self.assertEqual(self.outcomes(report), ["applied"])
        self.assertEqual(self.entry(self.payload())["application"]["status"], "applied")

    def test_a_decision_message_is_read_as_a_reply_not_a_receipt(self):
        decision = receipt(subject="Summer Research Fellowship 2027: Your application has been received")
        decision["body"] = ("We have received your application. We would like to "
                           "invite you to an interview in February.")

        report = fellowships_mail.run_intake(ReadOnlyInbox([decision]), now=NOW)

        self.assertEqual(self.outcomes(report), ["replied"])
        self.assertEqual(self.entry(self.payload())["application"], {
            "status": "heard_back",
            "source": "email",
            "updated_at": NOW.isoformat(),
            "outcome": "interview",
            "receipt": {"message_id": "m-1", "link": LINK, "received_at": RECEIVED},
        })

    def test_a_receipt_with_conditional_interview_boilerplate_stays_applied(self):
        boilerplate = (
            "Thank you for applying. If your application is shortlisted, we will "
            "invite you to an interview in February.",
            "Thank you for applying. Shortlisted candidates will be invited to an "
            "interview in February.",
        )
        inbox = ReadOnlyInbox([])
        for index, body in enumerate(boilerplate):
            with self.subTest(body=body):
                message = receipt(
                    message_id="m-" + str(index), subject="Summer Research Fellowship 2027",
                    received_at="2026-12-26T08:0" + str(index) + ":00+00:00")
                message["body"] = body
                inbox.messages.append(message)

                report = fellowships_mail.run_intake(inbox, now=NOW)

                self.assertEqual(self.outcomes(report), ["applied"])
                application = self.entry(self.payload())["application"]
                self.assertEqual(application["status"], "applied")
                self.assertNotIn("outcome", application)

    def test_a_message_without_a_receipt_statement_is_ignored(self):
        bulletin = receipt(subject="Departmental newsletter")
        bulletin["body"] = "Our spring seminar series starts next month."

        report = fellowships_mail.run_intake(ReadOnlyInbox([bulletin]), now=NOW)

        self.assertEqual(self.outcomes(report), ["ignored"])
        self.assertEqual(self.entry(self.payload())["application"], UNSET)


class CheckpointTests(MailTestCase):
    def test_a_repeat_poll_reads_only_messages_after_the_last_check(self):
        inbox = ReadOnlyInbox([receipt()])
        fellowships_mail.run_intake(inbox, now=NOW)
        inbox.messages.append(receipt(
            message_id="m-2", sender="europe.example.org",
            subject="Undergraduate Research Studentship Summer 2027",
            received_at="2026-12-28T08:00:00+00:00"))

        report = fellowships_mail.run_intake(inbox, now=LATER)

        self.assertEqual(inbox.since, [None, RECEIVED])
        self.assertEqual(report["results"], [{
            "message_id": "m-2",
            "outcome": "applied",
            "opportunities": [EUROPE],
        }])
        payload = self.payload(now=LATER)
        self.assertEqual(self.entry(payload)["application"]["updated_at"], NOW.isoformat())
        self.assertEqual(self.entry(payload, EUROPE)["application"]["status"], "applied")

    def test_the_checkpoint_survives_a_restart(self):
        fellowships_mail.run_intake(ReadOnlyInbox([receipt()]), now=NOW)

        restarted = importlib.reload(fellowships_mail)
        inbox = ReadOnlyInbox([receipt()])
        report = restarted.run_intake(inbox, now=LATER)

        self.assertEqual(inbox.since, [RECEIVED])
        self.assertEqual(report["results"], [])
        self.assertEqual(self.entry(self.payload(now=LATER))["application"]["updated_at"],
                         NOW.isoformat())

    def test_a_message_delivered_twice_is_not_reprocessed(self):
        fellowships_mail.run_intake(ReadOnlyInbox([receipt()]), now=NOW)

        report = fellowships_mail.run_intake(ReplayingInbox([receipt()]), now=LATER)

        self.assertEqual(report["results"], [])
        self.assertEqual(self.entry(self.payload(now=LATER))["application"]["updated_at"],
                         NOW.isoformat())

    def test_a_broken_checkpoint_is_reported_and_left_untouched(self):
        path = os.path.join(self.dir, fellowships_mail.CHECKPOINT_FILE)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")

        with self.assertRaises(ValueError):
            fellowships_mail.run_intake(ReadOnlyInbox([receipt()]), now=NOW)

        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{not json")
        self.assertEqual(self.entry(self.payload())["application"], UNSET)


class OperatorOwnershipTests(MailTestCase):
    def test_a_receipt_does_not_overwrite_a_manual_correction(self):
        fellowships_status.set_status(MARKED, fellowships_status.HEARD_BACK, now=NOW)

        report = fellowships_mail.run_intake(ReadOnlyInbox([receipt()]), now=LATER)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "preserved",
            "opportunities": [MARKED],
        }])
        self.assertEqual(self.entry(self.payload())["application"], {
            "status": "heard_back",
            "source": "manual",
            "updated_at": NOW.isoformat(),
        })

    def test_the_intake_never_mutates_the_mailbox(self):
        inbox = ReadOnlyInbox([receipt()])

        fellowships_mail.run_intake(inbox, now=NOW)

        self.assertEqual(inbox.mutations, [])
        self.assertEqual(len(inbox.since), 1)


REPLY = {
    "interview": "We would like to invite you to an interview on 12 February.",
    "action_needed": "Please provide a transcript of your degree by 5 January.",
    "offer": "We are pleased to offer you a place on the Summer Research Fellowship.",
    "rejection": "We regret to inform you that your application was unsuccessful.",
}


class ReplyOutcomeTests(MailTestCase):
    """A clear, uniquely matched reply moves the application to heard back."""

    def test_a_clear_interview_reply_records_heard_back(self):
        report = fellowships_mail.run_intake(
            ReadOnlyInbox([reply(body=REPLY["interview"])]), now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "replied",
            "opportunities": [MARKED],
        }])
        application = self.entry(self.payload())["application"]
        self.assertEqual(application["status"], "heard_back")
        self.assertEqual(application["source"], "email")
        self.assertEqual(application["updated_at"], NOW.isoformat())
        self.assertEqual(application["outcome"], "interview")
        self.assertEqual(application["receipt"],
                         {"message_id": "m-1", "link": LINK, "received_at": RECEIVED})

    def test_every_supported_reply_outcome_is_labelled(self):
        inbox = ReadOnlyInbox([])
        for index, (outcome, body) in enumerate(REPLY.items()):
            with self.subTest(outcome=outcome):
                inbox.messages.append(reply(
                    message_id="m-" + str(index),
                    received_at="2026-12-20T08:0" + str(index) + ":00+00:00",
                    body=body))
                fellowships_mail.run_intake(inbox, now=NOW)

                application = self.entry(self.payload())["application"]
                self.assertEqual(application["status"], "heard_back")
                self.assertEqual(application["outcome"], outcome)

    def test_a_reply_that_names_two_outcomes_records_no_label(self):
        ambiguous = ("We regret to inform you that we cannot offer you a place "
                     "on the programme.")
        report = fellowships_mail.run_intake(ReadOnlyInbox([reply(body=ambiguous)]), now=NOW)

        self.assertEqual(self.outcomes(report), ["replied"])
        application = self.entry(self.payload())["application"]
        self.assertEqual(application["status"], "heard_back")
        self.assertNotIn("outcome", application)

    def test_a_reply_without_a_supported_outcome_records_no_label(self):
        waitlist = "You have been placed on the waiting list for the programme."
        report = fellowships_mail.run_intake(ReadOnlyInbox([reply(body=waitlist)]), now=NOW)

        self.assertEqual(self.outcomes(report), ["replied"])
        application = self.entry(self.payload())["application"]
        self.assertEqual(application["status"], "heard_back")
        self.assertNotIn("outcome", application)

    def test_a_reply_from_an_unrelated_sender_changes_nothing(self):
        report = fellowships_mail.run_intake(
            ReadOnlyInbox([reply(sender="newsletter.example.net", body=REPLY["offer"])]),
            now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "unmatched",
            "opportunities": [],
        }])
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_a_reply_from_a_shared_relay_is_left_for_review(self):
        report = fellowships_mail.run_intake(
            ReadOnlyInbox([reply(sender="example.org", body=REPLY["interview"])]), now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "ambiguous",
            "opportunities": [MARKED, EUROPE, AUTUMN, ROLLING],
        }])
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_a_newsletter_about_an_interview_workshop_changes_nothing(self):
        bulletin = reply(subject="Careers newsletter",
                         body="Join our interview skills workshop on 8 January.")

        report = fellowships_mail.run_intake(ReadOnlyInbox([bulletin]), now=NOW)

        self.assertEqual(self.outcomes(report), ["ignored"])
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_a_receipt_does_not_regress_a_recorded_reply(self):
        inbox = ReadOnlyInbox([reply(body=REPLY["offer"])])
        fellowships_mail.run_intake(inbox, now=NOW)
        inbox.messages.append(receipt(
            message_id="m-2", received_at="2026-12-28T08:00:00+00:00"))

        report = fellowships_mail.run_intake(inbox, now=LATER)

        self.assertEqual(report["results"], [{
            "message_id": "m-2",
            "outcome": "preserved",
            "opportunities": [MARKED],
        }])
        application = self.entry(self.payload(now=LATER))["application"]
        self.assertEqual(application["status"], "heard_back")
        self.assertEqual(application["outcome"], "offer")
        self.assertEqual(application["updated_at"], NOW.isoformat())

    def test_a_reply_does_not_overwrite_a_manual_correction(self):
        fellowships_status.set_status(MARKED, fellowships_status.APPLIED, now=NOW)

        report = fellowships_mail.run_intake(
            ReadOnlyInbox([reply(body=REPLY["rejection"])]), now=LATER)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "preserved",
            "opportunities": [MARKED],
        }])
        self.assertEqual(self.entry(self.payload())["application"], {
            "status": "applied",
            "source": "manual",
            "updated_at": NOW.isoformat(),
        })

    def test_a_newer_clear_reply_advances_a_manual_application(self):
        fellowships_status.set_status(MARKED, fellowships_status.APPLIED, now=NOW)
        report = fellowships_mail.run_intake(ReadOnlyInbox([reply(
            received_at="2026-12-28T08:00:00+00:00", body=REPLY["offer"])]), now=LATER)
        self.assertEqual(self.outcomes(report), ["replied"])
        application = self.entry(self.payload(now=LATER))["application"]
        self.assertEqual((application["status"], application["outcome"]), ("heard_back", "offer"))

    def test_a_reply_delivered_twice_is_not_reprocessed(self):
        fellowships_mail.run_intake(ReadOnlyInbox([reply(body=REPLY["interview"])]), now=NOW)

        report = fellowships_mail.run_intake(
            ReplayingInbox([reply(body=REPLY["interview"])]), now=LATER)

        self.assertEqual(report["results"], [])
        application = self.entry(self.payload(now=LATER))["application"]
        self.assertEqual(application["updated_at"], NOW.isoformat())
        self.assertEqual(application["outcome"], "interview")


class QuietHandler(dashboard_server.Handler):
    def log_message(self, *args):
        pass


class ReceiptLinkBoundaryTests(MailTestCase):
    def setUp(self):
        super().setUp()
        self.www = tempfile.mkdtemp(prefix="fellowships-www-")
        self.addCleanup(shutil.rmtree, self.www, ignore_errors=True)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=self.www))
        self.addCleanup(self._stop_server)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:" + str(self.server.server_address[1])

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_the_matched_receipt_reaches_the_shortlist_endpoint(self):
        fellowships_mail.run_intake(ReadOnlyInbox([receipt()]), now=NOW)

        payload = self.get(fellowships_api.SHORTLIST_PATH)

        self.assertEqual(self.entry(payload)["application"]["receipt"],
                         {"message_id": "m-1", "link": LINK, "received_at": RECEIVED})

    def test_the_reply_outcome_reaches_the_shortlist_endpoint(self):
        fellowships_mail.run_intake(
            ReadOnlyInbox([reply(body=REPLY["interview"])]), now=NOW)

        payload = self.get(fellowships_api.SHORTLIST_PATH)

        application = self.entry(payload)["application"]
        self.assertEqual(application["status"], "heard_back")
        self.assertEqual(application["outcome"], "interview")
        self.assertEqual(application["receipt"]["link"], LINK)
