"""Needs review for unclear Fellowships mail (ticket #12).

A message that reaches several intakes is held for review instead of changing a
status. The hold names the message, its intakes and, for a reply it can read, the
outcome the local word lists found. The operator links one intake or dismisses the
message, and only a link writes a status. Nothing raw from the mailbox is kept.
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer

import dashboard_server
import fellowships
import fellowships_api
import fellowships_classify
import fellowships_mail
import fellowships_review
import fellowships_status
from tests.test_fellowships_mail import (
    AUTUMN, EUROPE, FIXTURES, LATER, LINK, MARKED, NOW, RECEIVED, ROLLING, UNSET,
    ReadOnlyInbox, ReplayingInbox, receipt, reply)

SHARED = [MARKED, EUROPE, AUTUMN, ROLLING]
WRITE_TOKEN = "test-token"


class RecordingModel:
    """A stand-in for the redacted fallback that keeps what it was asked."""

    def __init__(self, answer=None):
        self.answer = answer if answer is not None else {}
        self.calls = []

    def __call__(self, view):
        self.calls.append(view)
        return self.answer


class FailingModel:
    def __call__(self, view):
        raise RuntimeError("the provider is unavailable")


class QuietHandler(dashboard_server.Handler):
    def log_message(self, *args):
        pass


class ReviewTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fellowships-review-")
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
        return fellowships_review.attach_review(
            fellowships_status.attach_status(fellowships.load_shortlist(now=now)))

    def entry(self, payload, identifier=MARKED):
        for bucket in ("open", "later"):
            for item in payload[bucket]:
                if item["id"] == identifier:
                    return item
        raise AssertionError(identifier + " is not in the visible shortlist")

    def hold(self, sender="example.org", classifier=None, message=None):
        return fellowships_mail.run_intake(
            ReadOnlyInbox([message if message is not None else receipt(sender=sender)]),
            now=NOW, classifier=classifier)

    def review_file(self):
        with open(fellowships_review.review_path(), encoding="utf-8") as handle:
            return handle.read()


class HoldTests(ReviewTestCase):
    def test_a_shared_relay_receipt_is_held_for_review(self):
        report = fellowships_mail.run_intake(
            ReadOnlyInbox([receipt(sender="example.org")]), now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "ambiguous",
            "opportunities": SHARED,
        }])
        self.assertEqual(self.payload()["review"], [{
            "message_id": "m-1",
            "link": LINK,
            "received_at": RECEIVED,
            "kind": "receipt",
            "candidates": SHARED,
            "state": "needs_review",
        }])

    def test_a_held_message_changes_no_status(self):
        fellowships_mail.run_intake(ReadOnlyInbox([receipt(sender="example.org")]), now=NOW)

        for item in self.payload()["open"] + self.payload()["later"]:
            self.assertEqual(item["application"], UNSET)

    def test_a_held_message_keeps_no_email_text(self):
        message = receipt(sender="example.org")
        message["subject"] = "SENTINEL-SUBJECT Priya Raman"
        message["body"] = ("We have received your application for the SENTINEL-BODY "
                           "Summer Research Fellowship 2027. Reply to "
                           "priya.raman@private.example or quote 1234567.")

        fellowships_mail.run_intake(ReadOnlyInbox([message]), now=NOW)

        stored = self.review_file()
        for secret in ("SENTINEL-SUBJECT", "SENTINEL-BODY", "Priya", "priya.raman",
                       "1234567", "private.example"):
            self.assertNotIn(secret, stored)
        self.assertIn("m-1", stored)

    def test_a_held_message_without_a_link_is_still_held(self):
        message = receipt(sender="example.org")
        message["link"] = "javascript:alert(1)"

        fellowships_mail.run_intake(ReadOnlyInbox([message]), now=NOW)

        self.assertIsNone(self.payload()["review"][0]["link"])

    def test_a_held_reply_keeps_the_local_label(self):
        decision = reply(sender="example.org")
        decision["body"] = ("We regret to inform you that your application was "
                           "unsuccessful.")

        report = fellowships_mail.run_intake(ReadOnlyInbox([decision]), now=NOW)

        self.assertEqual(report["results"], [{
            "message_id": "m-1",
            "outcome": "ambiguous",
            "opportunities": SHARED,
        }])
        held = self.payload()["review"][0]
        self.assertEqual(held["kind"], "reply")
        self.assertEqual(held["suggestion"], "rejection")
        self.assertEqual(held["suggestion_source"], "local")
        self.assertEqual(self.entry(self.payload(), EUROPE)["application"], UNSET)

    def test_a_held_reply_without_a_clear_decision_is_held_unlabelled(self):
        decision = reply(sender="example.org")
        decision["body"] = "You have been placed on the waiting list for the programme."

        fellowships_mail.run_intake(ReadOnlyInbox([decision]), now=NOW)

        held = self.payload()["review"][0]
        self.assertNotIn("suggestion", held)
        self.assertEqual(held["kind"], "reply")

    def test_only_unclear_application_mail_from_a_candidate_reaches_fallback(self):
        model = RecordingModel({"outcome": "interview"})
        messages = [
            reply("newsletter", subject="Department newsletter",
                  body="Applications open next week. Please confirm your attendance at the launch."),
            reply("external", sender="other.example.net", body="The panel has an update."),
            reply("waitlist", sender="example.org", body="You have been placed on the waiting list."),
            reply("unclear", subject="Your application", body="The panel has an update."),
        ]
        fellowships_mail.run_intake(ReadOnlyInbox(messages), now=NOW, classifier=model)

        self.assertEqual(model.calls, [{"subject": "Your application", "body": "The panel has an update."}])
        pending = {record["message_id"]: record for record in self.payload()["review"]}
        self.assertEqual(set(pending), {"waitlist", "unclear"})
        self.assertEqual(pending["unclear"]["candidates"], [MARKED])
        self.assertEqual(pending["unclear"]["suggestion"], "interview")
        self.assertEqual(self.entry(self.payload())["application"], UNSET)

    def test_the_fallback_reads_only_the_redacted_view(self):
        model = RecordingModel({"outcome": "action_needed"})
        decision = reply(sender="example.org")
        decision["body"] = ("Dear Priya,\nThe panel has an update. "
                           "Write to priya@private.example or quote 1234567.")

        fellowships_mail.run_intake(
            ReadOnlyInbox([decision]), now=NOW, classifier=model)

        self.assertEqual(model.calls, [fellowships_classify.view(decision)])
        self.assertNotIn("@", json.dumps(model.calls))
        self.assertEqual(self.payload()["review"][0]["suggestion"], "action_needed")
        self.assertEqual(self.payload()["review"][0]["suggestion_source"], "model")

    def test_a_receipt_never_reaches_the_fallback(self):
        model = RecordingModel({"outcome": "rejection"})

        fellowships_mail.run_intake(
            ReadOnlyInbox([receipt(sender="example.org")]), now=NOW, classifier=model)

        self.assertEqual(model.calls, [])
        self.assertNotIn("suggestion", self.payload()["review"][0])

    def test_a_failed_fallback_keeps_the_message_for_review(self):
        decision = reply(sender="example.org")
        decision["body"] = "Dear Priya,\nThe panel has an update."

        report = fellowships_mail.run_intake(
            ReadOnlyInbox([decision]), now=NOW, classifier=FailingModel())

        self.assertEqual([result["outcome"] for result in report["results"]], ["ambiguous"])
        held = self.payload()["review"][0]
        self.assertEqual(held["state"], "needs_review")
        self.assertNotIn("suggestion", held)
        self.assertTrue(held["fallback_failed"])
        for item in self.payload()["open"] + self.payload()["later"]:
            self.assertEqual(item["application"], UNSET)

    def test_a_replayed_message_is_not_held_twice(self):
        inbox = ReplayingInbox([receipt(sender="example.org")])

        fellowships_mail.run_intake(inbox, now=NOW)
        second = fellowships_mail.run_intake(inbox, now=LATER)

        self.assertEqual(second["results"], [])
        self.assertEqual(len(self.payload()["review"]), 1)

    def test_the_tab_reads_the_hold_from_the_shortlist_endpoint(self):
        fellowships_mail.run_intake(ReadOnlyInbox([receipt(sender="example.org")]), now=NOW)

        payload = fellowships_api._payload()

        self.assertEqual(len(payload["review"]), 1)
        self.assertEqual(payload["review"][0]["candidates"], SHARED)


class ResolutionTests(ReviewTestCase):
    def setUp(self):
        super().setUp()
        self.www = tempfile.mkdtemp(prefix="fellowships-review-www-")
        self.addCleanup(shutil.rmtree, self.www, ignore_errors=True)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=self.www))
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

    def send(self, body, token=WRITE_TOKEN, path=fellowships_api.REVIEW_PATH):
        request = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode("utf-8"), method="POST")
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("X-Dashboard-Token", token)
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def refused(self, body, token=WRITE_TOKEN):
        try:
            self.send(body, token)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))
        raise AssertionError("the write should have been refused")

class LinkTests(ResolutionTests):
    def test_a_link_names_the_intake_and_records_the_receipt(self):
        self.hold()

        status, body = self.send(
            {"id": "m-1", "action": "link", "opportunity": EUROPE})

        self.assertEqual(status, 200)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["id"], "m-1")
        self.assertEqual(body["review"]["state"], "linked")
        self.assertEqual(body["review"]["opportunity"], EUROPE)
        application = self.entry(self.get(fellowships_api.SHORTLIST_PATH), EUROPE)["application"]
        self.assertEqual(application["status"], "applied")
        self.assertEqual(application["source"], "email")
        self.assertEqual(application["receipt"], {
            "message_id": "m-1", "link": LINK, "received_at": RECEIVED})
        self.assertIsInstance(application["updated_at"], str)

    def test_linking_a_receipt_does_not_downgrade_heard_back(self):
        self.hold()
        fellowships_status.set_status(MARKED, fellowships_status.HEARD_BACK, now=NOW)
        self.send({"action": "link", "id": "m-1", "opportunity": MARKED})
        application = self.entry(self.get(fellowships_api.SHORTLIST_PATH))["application"]
        self.assertEqual(application["status"], "heard_back")

    def test_a_link_leaves_the_other_candidates_alone(self):
        self.hold()

        self.send({"id": "m-1", "action": "link", "opportunity": EUROPE})

        payload = self.get(fellowships_api.SHORTLIST_PATH)
        for identifier in SHARED:
            if identifier == EUROPE:
                continue
            self.assertEqual(self.entry(payload, identifier)["application"], UNSET)

    def test_a_linked_reply_is_read_back_as_heard_back(self):
        decision = reply(sender="example.org")
        decision["body"] = "We regret to inform you that your application was unsuccessful."
        fellowships_mail.run_intake(ReadOnlyInbox([decision]), now=NOW)

        status, body = self.send(
            {"id": "m-1", "action": "link", "opportunity": MARKED})

        self.assertEqual(status, 200)
        application = self.entry(
            self.get(fellowships_api.SHORTLIST_PATH), MARKED)["application"]
        self.assertEqual(application["status"], "heard_back")
        self.assertEqual(application["outcome"], "rejection")
        self.assertEqual(application["source"], "email")

    def test_a_model_label_is_offered_but_never_recorded(self):
        model = RecordingModel({"outcome": "interview"})
        decision = reply(sender="example.org")
        decision["body"] = "Dear Priya,\nThere is a change regarding your application."
        fellowships_mail.run_intake(
            ReadOnlyInbox([decision]), now=NOW, classifier=model)

        self.assertEqual(self.payload()["review"][0]["suggestion"], "interview")

        code, result = self.send({"id": "m-1", "action": "link", "opportunity": MARKED})

        self.assertEqual(code, 200)
        self.assertEqual(result["review"]["opportunity"], MARKED)
        payload = self.get(fellowships_api.SHORTLIST_PATH)
        self.assertEqual(payload["review"], [])
        self.assertEqual(self.entry(payload, MARKED)["application"], UNSET)

    def test_a_link_empties_the_review_list(self):
        self.hold()

        self.send({"id": "m-1", "action": "link", "opportunity": EUROPE})

        self.assertEqual(self.get(fellowships_api.SHORTLIST_PATH)["review"], [])

    def test_a_link_survives_a_fresh_read(self):
        self.hold()

        self.send({"id": "m-1", "action": "link", "opportunity": EUROPE})

        fellowships_api.invalidate()
        record = fellowships_review.load_review()["messages"]["m-1"]
        self.assertEqual(record["state"], "linked")
        self.assertIsInstance(record["resolved_at"], str)

    def test_a_link_needs_the_write_token(self):
        self.hold()

        code, body = self.refused(
            {"id": "m-1", "action": "link", "opportunity": EUROPE}, token=None)

        self.assertEqual(code, 403)
        self.assertEqual(body["ok"], False)
        for item in self.payload()["open"] + self.payload()["later"]:
            self.assertEqual(item["application"], UNSET)
        self.assertEqual(len(self.payload()["review"]), 1)

    def test_a_link_to_an_unknown_intake_is_refused(self):
        self.hold()

        code, _body = self.refused(
            {"id": "m-1", "action": "link", "opportunity": "summer-2027-nowhere"})

        self.assertEqual(code, 400)
        for item in self.payload()["open"] + self.payload()["later"]:
            self.assertEqual(item["application"], UNSET)

    def test_a_link_for_an_unknown_message_is_refused(self):
        code, _body = self.refused(
            {"id": "m-9", "action": "link", "opportunity": EUROPE})

        self.assertEqual(code, 400)
        self.assertEqual(self.payload()["review"], [])

    def test_a_link_without_an_intake_is_refused(self):
        self.hold()

        code, _body = self.refused({"id": "m-1", "action": "link"})

        self.assertEqual(code, 400)
        self.assertEqual(len(self.payload()["review"]), 1)


class DismissTests(ResolutionTests):
    def test_a_dismissal_changes_no_status(self):
        self.hold()

        status, body = self.send({"id": "m-1", "action": "dismiss"})

        self.assertEqual(status, 200)
        self.assertEqual(body["review"]["state"], "dismissed")
        self.assertNotIn("opportunity", body["review"])
        payload = self.get(fellowships_api.SHORTLIST_PATH)
        self.assertEqual(payload["review"], [])
        for item in payload["open"] + payload["later"]:
            self.assertEqual(item["application"], UNSET)

    def test_a_dismissed_message_cannot_be_linked(self):
        self.hold()
        self.send({"id": "m-1", "action": "dismiss"})

        code, _body = self.refused(
            {"id": "m-1", "action": "link", "opportunity": EUROPE})

        self.assertEqual(code, 400)
        for item in self.payload()["open"] + self.payload()["later"]:
            self.assertEqual(item["application"], UNSET)

    def test_a_second_dismissal_is_refused(self):
        self.hold()
        self.send({"id": "m-1", "action": "dismiss"})

        code, _body = self.refused({"id": "m-1", "action": "dismiss"})

        self.assertEqual(code, 400)

    def test_an_unknown_action_is_refused(self):
        self.hold()

        code, _body = self.refused({"id": "m-1", "action": "resolve"})

        self.assertEqual(code, 400)
        self.assertEqual(len(self.payload()["review"]), 1)


class ReviewFileTests(ReviewTestCase):
    def test_a_missing_file_reads_as_empty(self):
        self.assertEqual(fellowships_review.load_review(), {"messages": {}})

    def test_a_broken_file_is_reported_not_overwritten(self):
        self.hold()
        broken = '{"messages": {"m-1": {"state": "unknown"}}}'
        with open(fellowships_review.review_path(), "w", encoding="utf-8") as handle:
            handle.write(broken)

        payload = self.payload()

        self.assertEqual(payload["review"], [])
        self.assertIn("review_error", payload)
        with open(fellowships_review.review_path(), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), broken)

    def test_a_broken_file_stops_a_link(self):
        self.hold()
        with open(fellowships_review.review_path(), "w", encoding="utf-8") as handle:
            handle.write("{")

        with self.assertRaises(ValueError):
            fellowships_review.link("m-1", EUROPE)
