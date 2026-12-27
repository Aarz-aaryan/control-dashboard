"""Manual application status in the Fellowships tab (ticket #9).

The operator marks an application as not applied, applied or heard back. Status
and its manual provenance live in their own file, so a discovery refresh cannot
overwrite them, and they are written and read back at the dashboard boundary.
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import dashboard_server
import fellowships
import fellowships_api
import fellowships_status
import fellowships_mail_proton
from tests.test_fellowships_mail_proton import ARRIVED, Body, FakeProton, Summary

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "fellowships")
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
LATER = NOW + timedelta(days=3)
MARKED = "summer-2027-uk-lab"
UNSET = {"status": "not_applied", "source": None, "updated_at": None}
WRITE_TOKEN = "test-token"


class QuietHandler(dashboard_server.Handler):
    def log_message(self, *args):
        pass


class StatusTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fellowships-status-")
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
        return fellowships_status.attach_status(fellowships.load_shortlist(now=now), self.dir)

    def entry(self, payload, identifier=MARKED):
        for bucket in ("open", "later"):
            for item in payload[bucket]:
                if item["id"] == identifier:
                    return item
        raise AssertionError(identifier + " is not in the visible shortlist")


class StatusPersistenceTests(StatusTestCase):
    def test_operator_marks_an_application_applied_with_manual_provenance(self):
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

        stored = fellowships_status.set_status(MARKED, fellowships_status.APPLIED, now=NOW)

        self.assertEqual(stored, {
            "status": "applied",
            "source": "manual",
            "updated_at": NOW.isoformat(),
        })
        self.assertEqual(fellowships_status.load_status(self.dir)[MARKED], stored)
        self.assertEqual(self.entry(self.payload())["application"], stored)

    def test_status_survives_a_discovery_refresh(self):
        fellowships_status.set_status(MARKED, fellowships_status.APPLIED, now=NOW)
        source_path = os.path.join(self.dir, fellowships.SOURCE_FILE)
        with open(source_path, encoding="utf-8") as handle:
            source = json.load(handle)
        source["captured_at"] = "2026-12-27T10:00:00Z"
        fresh = json.loads(json.dumps(source["opportunities"][0]))
        fresh["id"] = "summer-2027-new-lab"
        source["opportunities"].append(fresh)
        with open(source_path, "w", encoding="utf-8") as handle:
            json.dump(source, handle)

        payload = self.payload()

        self.assertEqual(payload["source"]["captured_at"], "2026-12-27T10:00:00Z")
        self.assertIn("summer-2027-new-lab", [item["id"] for item in payload["open"]])
        kept = self.entry(payload)["application"]
        self.assertEqual(kept["status"], "applied")
        self.assertEqual(kept["source"], "manual")
        self.assertEqual(kept["updated_at"], NOW.isoformat())
        self.assertEqual(self.entry(payload, "summer-2027-new-lab")["application"], UNSET)

    def test_correction_replaces_the_status_and_keeps_manual_provenance(self):
        fellowships_status.set_status(MARKED, fellowships_status.APPLIED, now=NOW)

        stored = fellowships_status.set_status(MARKED, fellowships_status.HEARD_BACK, now=LATER)

        self.assertEqual(stored["status"], "heard_back")
        self.assertEqual(stored["source"], "manual")
        self.assertEqual(stored["updated_at"], LATER.isoformat())
        self.assertEqual(len(fellowships_status.load_status(self.dir)), 1)
        self.assertEqual(self.entry(self.payload())["application"], stored)

    def test_intake_availability_is_independent_of_application_status(self):
        before = self.payload()

        fellowships_status.set_status(MARKED, fellowships_status.HEARD_BACK, now=NOW)

        after = self.payload()
        self.assertEqual(after["counts"], before["counts"])
        self.assertEqual(self.entry(after)["bucket"], "open")
        self.assertEqual([item["id"] for item in after["open"]][0], MARKED)

    def test_unrecorded_entries_read_as_not_applied_without_provenance(self):
        payload = self.payload()
        self.assertEqual(len(payload["open"]) + len(payload["later"]), 4)
        for item in payload["open"] + payload["later"]:
            self.assertEqual(item["application"], UNSET)

    def test_unknown_status_value_is_rejected_and_writes_nothing(self):
        with self.assertRaises(ValueError):
            fellowships_status.set_status(MARKED, "maybe", now=NOW)

        self.assertEqual(fellowships_status.load_status(self.dir), {})
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_malformed_status_file_does_not_hide_the_shortlist(self):
        path = os.path.join(self.dir, fellowships_status.STATUS_FILE)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write('{"opportunities": {"summer-2027-uk-lab": {"status": "maybe"}}}')

        payload = self.payload()

        self.assertEqual(len(payload["open"]), 2)
        self.assertIn("status_error", payload)
        self.assertEqual(self.entry(payload)["application"], UNSET)
        with self.assertRaises(ValueError):
            fellowships_status.set_status(MARKED, fellowships_status.APPLIED, now=NOW)

    def test_concurrent_writers_keep_every_status(self):
        identifiers = ["concurrent-" + str(index) for index in range(8)]
        errors = []

        def mark(identifier):
            try:
                fellowships_status.set_status(identifier, fellowships_status.APPLIED, now=NOW)
            except Exception as error:
                errors.append(error)

        threads = [threading.Thread(target=mark, args=(name,)) for name in identifiers]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(set(fellowships_status.load_status(self.dir)), set(identifiers))


RECEIPT = {"message_id": "m-1", "link": "https://mail.proton.me/u/0/all-mail/m-1",
           "received_at": "2026-12-26T08:00:00+00:00"}


class ReplyOutcomeRecordTests(StatusTestCase):
    """A reply outcome is stored beside the status, and only a known one."""

    def test_a_reply_outcome_is_stored_and_read_back(self):
        stored = fellowships_status.set_status(
            MARKED, fellowships_status.HEARD_BACK, now=NOW, source="email",
            outcome="interview", receipt=RECEIPT)

        expected = {
            "status": "heard_back",
            "source": "email",
            "updated_at": NOW.isoformat(),
            "outcome": "interview",
            "receipt": RECEIPT,
        }
        self.assertEqual(stored, expected)
        self.assertEqual(fellowships_status.load_status(self.dir)[MARKED], expected)
        self.assertEqual(self.entry(self.payload())["application"], expected)

    def test_a_status_without_a_reply_outcome_stays_unchanged(self):
        stored = fellowships_status.set_status(MARKED, fellowships_status.APPLIED, now=NOW)

        self.assertNotIn("outcome", stored)
        self.assertEqual(self.entry(self.payload())["application"], stored)

    def test_an_unsupported_reply_outcome_is_rejected_and_writes_nothing(self):
        with self.assertRaises(ValueError):
            fellowships_status.set_status(
                MARKED, fellowships_status.HEARD_BACK, now=NOW,
                source="email", outcome="maybe", receipt=RECEIPT)

        self.assertEqual(fellowships_status.load_status(self.dir), {})
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_an_unsupported_outcome_in_the_file_does_not_hide_the_shortlist(self):
        path = os.path.join(self.dir, fellowships_status.STATUS_FILE)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"opportunities": {MARKED: {
                "status": "heard_back",
                "source": "email",
                "updated_at": NOW.isoformat(),
                "outcome": "maybe",
            }}}))

        payload = self.payload()

        self.assertEqual(len(payload["open"]), 2)
        self.assertIn("status_error", payload)
        self.assertEqual(self.entry(payload)["application"], UNSET)


class BoundaryTests(StatusTestCase):
    def setUp(self):
        super().setUp()
        self.www = tempfile.mkdtemp(prefix="fellowships-www-")
        self.addCleanup(shutil.rmtree, self.www, ignore_errors=True)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=self.www))
        previous = dashboard_server.WRITE_TOKEN
        dashboard_server.WRITE_TOKEN = WRITE_TOKEN
        self.addCleanup(self._stop_server, previous)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:" + str(self.server.server_address[1])

    def _stop_server(self, previous):
        dashboard_server.WRITE_TOKEN = previous
        self.server.shutdown()
        self.server.server_close()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def send(self, body, token=WRITE_TOKEN, path=fellowships_api.STATUS_PATH):
        request = urllib.request.Request(
            self.base + path,
            data=body,
            method="POST",
        )
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("X-Dashboard-Token", token)
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def post(self, body, token=WRITE_TOKEN):
        return self.send(json.dumps(body).encode("utf-8"), token)

    def rejected(self, body, token=WRITE_TOKEN):
        payload = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        try:
            self.send(payload, token)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))
        raise AssertionError("the boundary accepted the write")

    def history(self, body, token=WRITE_TOKEN):
        try:
            return self.send(json.dumps(body).encode(), token, '/api/fellowships/history')
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_history_uses_only_the_selected_intake_scope_and_shared_review(self):
        phrase = 'Example Institute Summer Research Intake 2027'
        path = Path(self.dir, 'source.json')
        source = json.loads(path.read_text())
        source['opportunities'][0].update(mail_history_subject=phrase, deadline=None)
        source['opportunities'][1]['deadline'] = None
        path.write_text(json.dumps(source))

        class ScopedMailbox(FakeProton):
            def list_messages(self, *, label, subject, limit, page):
                self.listings.append((label, subject))
                return self._page(limit, page)

        mailbox = ScopedMailbox([
            Summary('receipt', ARRIVED, phrase),
            Summary('ambiguous', ARRIVED, phrase, sender='office@example.org'),
            Summary('wrong-intake', ARRIVED, phrase, sender='office@europe.example.org'),
            Summary('wrong-subject', ARRIVED, 'Summer Research Fellowship 2026'),
        ])
        with patch.dict(os.environ, {'FELLOWSHIPS_PROTON_SESSION': ''}), patch.object(
                fellowships_mail_proton, 'proton_client') as open_client:
            self.assertEqual(self.history({'id': MARKED})[0], 409)
            open_client.assert_not_called()

        with patch.dict(os.environ, {'FELLOWSHIPS_PROTON_SESSION': '/fake/session',
                                     'FELLOWSHIPS_PROTON_LABEL': 'applications'}), patch.object(
                fellowships_mail_proton, 'proton_client', return_value=mailbox) as open_client:
            self.assertEqual(self.history({'id': MARKED}, token='')[0], 403)
            self.assertEqual(self.history({'id': ['invalid']})[0], 400)
            self.assertEqual(self.history({'id': 'summer-2027-eu-institute'})[0], 409)
            open_client.assert_not_called()
            before = self.get(fellowships_api.SHORTLIST_PATH)
            self.assertTrue(self.entry(before)['history_available'])
            self.assertNotIn(phrase, json.dumps(before))
            self.assertEqual(self.history({'id': MARKED, 'subject': 'anything'})[0], 400)
            self.assertEqual(self.history({'id': MARKED}), (200, {
                'ok': True, 'matched': 3, 'updated': 1, 'review': 1, 'preserved': 0,
                'duplicates': 0,
            }))
            self.assertEqual(mailbox.listings, [('applications', phrase)])
            self.assertCountEqual(mailbox.reads, ['receipt', 'ambiguous', 'wrong-intake'])
            self.assertEqual(mailbox.mutations, [])
            after = self.get(fellowships_api.SHORTLIST_PATH)
            self.assertEqual(self.entry(after)['application']['receipt']['message_id'], 'receipt')
            self.assertEqual(self.entry(after, 'summer-2027-eu-institute')['application'], UNSET)
            self.assertEqual([row['message_id'] for row in after['review']], ['ambiguous'])

            self.post({'id': MARKED, 'status': 'not_applied'})
            mailbox.messages.append(Summary('new-reply', ARRIVED, phrase))
            mailbox.bodies['new-reply'] = Body(text='We invite you to an interview.')
            code, report = self.history({'id': MARKED})
            self.assertEqual(code, 200)
            self.assertEqual(report['preserved'], 1)
            self.assertEqual(report['duplicates'], 2)
            application = self.entry(self.get(fellowships_api.SHORTLIST_PATH))['application']
            self.assertEqual((application['status'], application['source']), ('not_applied', 'manual'))

            # A history search before the first scheduled run must not seed the poll.
            poll = FakeProton([Summary('anchor', ARRIVED - timedelta(hours=1))])
            output = StringIO()
            self.assertEqual(fellowships_mail_proton.main([], open_client=lambda _: poll,
                                                           out=output), 0)
            self.assertTrue(json.loads(output.getvalue())['seeded'])
            self.assertEqual(poll.reads, [])

            # A search after seeding must not advance past unrelated new mail.
            recent = ARRIVED + timedelta(hours=2)
            mailbox.messages.append(Summary('history-newest', recent, phrase))
            self.assertEqual(self.history({'id': MARKED})[1]['preserved'], 1)
            poll = FakeProton([Summary('history-newest', recent, phrase),
                               Summary('poll-only', ARRIVED, sender='office@europe.example.org')])
            output = StringIO()
            self.assertEqual(fellowships_mail_proton.main([], open_client=lambda _: poll,
                                                           out=output), 0)
            self.assertEqual([row['message_id'] for row in json.loads(output.getvalue())['results']],
                             ['poll-only'])
            self.assertEqual(self.history({'id': MARKED})[1]['duplicates'], 4)

            mailbox.unreadable.add('history-newest')
            code, report = self.history({'id': MARKED})
            self.assertEqual(code, 502)
            self.assertIn('did not complete', report['error'])
            self.assertNotIn('history-newest', report['error'])
            self.assertEqual(mailbox.mutations + poll.mutations, [])

    def test_boundary_records_a_status_and_the_next_read_shows_it(self):
        self.assertEqual(self.entry(self.get(fellowships_api.SHORTLIST_PATH))["application"], UNSET)

        code, body = self.post({"id": MARKED, "status": "applied"})

        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["application"]["status"], "applied")
        self.assertEqual(body["application"]["source"], "manual")
        shown = self.entry(self.get(fellowships_api.SHORTLIST_PATH))["application"]
        self.assertEqual(shown["status"], "applied")
        self.assertEqual(shown["source"], "manual")

    def test_boundary_rejects_a_write_without_the_token(self):
        code, body = self.rejected({"id": MARKED, "status": "applied"}, token="")

        self.assertEqual(code, 403)
        self.assertFalse(body["ok"])
        self.assertEqual(fellowships_status.load_status(self.dir), {})

    def test_boundary_rejects_an_unknown_status_value(self):
        code, body = self.rejected({"id": MARKED, "status": "maybe"})

        self.assertEqual(code, 400)
        self.assertIn("not_applied", body["error"])
        self.assertEqual(fellowships_status.load_status(self.dir), {})

    def test_boundary_rejects_an_opportunity_outside_the_shortlist(self):
        code, body = self.rejected({"id": "unpaid-internship", "status": "applied"})

        self.assertEqual(code, 400)
        self.assertIn("unpaid-internship", body["error"])
        self.assertEqual(fellowships_status.load_status(self.dir), {})

    def test_boundary_rejects_a_body_that_is_not_json(self):
        code, _body = self.rejected(b"not json")

        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
