"""Local-first reading of unclear Fellowships mail (ticket #12).

A message that reaches several intakes is unclear. The local word lists decide
what the message states; only a reply that the word lists cannot label reaches
a model, and then only the redacted subject and body do. The model names one
outcome label or nothing. It never sees the sender, the link or the candidates,
so it cannot settle which application the message belongs to.
"""
import json
import unittest

import fellowships_classify

NOTICE = {
    "id": "m-1",
    "received_at": "2026-12-26T08:00:00+00:00",
    "sender": "fellowships@example.org",
    "subject": "Your application to the Example Institute",
    "body": ("Dear Priya,\n"
             "We have placed you on the waiting list for the programme.\n"
             "Questions: fellowships@research.example.org or "
             "https://research.example.org/faq\n"
             "Quote <abc.123@research.example.org> or student number 1234567."),
    "link": "https://mail.proton.me/u/0/all-mail/m-1",
}


class RecordingModel:
    """A stand-in for the redacted fallback that keeps what it was asked."""

    def __init__(self, answer=None):
        self.answer = answer if answer is not None else {}
        self.calls = []

    def __call__(self, view):
        self.calls.append(view)
        return self.answer


class UncalledModel:
    def __init__(self):
        self.calls = []

    def __call__(self, view):
        self.calls.append(view)
        raise AssertionError("the fallback must not be asked")


class FailingModel:
    def __call__(self, view):
        raise RuntimeError("the provider is unavailable")


class RedactionTests(unittest.TestCase):
    def test_an_address_is_replaced(self):
        self.assertEqual(
            fellowships_classify.redact("write to fellowships@research.example.org today"),
            "write to [email] today")

    def test_a_link_is_replaced(self):
        self.assertEqual(
            fellowships_classify.redact("see https://research.example.org/faq today"),
            "see [link] today")

    def test_a_message_identifier_is_replaced(self):
        self.assertEqual(
            fellowships_classify.redact("quote <abc.123@research.example.org> here"),
            "quote [message-id] here")

    def test_a_personal_number_is_replaced_but_the_year_stays(self):
        self.assertEqual(
            fellowships_classify.redact("student number 1234567 for 2027"),
            "student number [number] for 2027")

    def test_a_greeting_name_is_replaced(self):
        self.assertEqual(
            fellowships_classify.redact("Dear Priya,\nThank you."),
            "Dear [name],\nThank you.")


class ModelViewTests(unittest.TestCase):
    def test_the_view_holds_only_the_redacted_subject_and_body(self):
        view = fellowships_classify.view(NOTICE)

        self.assertEqual(sorted(view), ["body", "subject"])
        self.assertEqual(view["subject"], "Your application to the Example Institute")

    def test_the_view_carries_no_identity(self):
        text = json.dumps(fellowships_classify.view(NOTICE))

        for leaked in ("@", "http", "Priya", "1234567", "m-1", "all-mail"):
            self.assertNotIn(leaked, text)

    def test_a_message_without_text_yields_empty_fields(self):
        view = fellowships_classify.view({"id": "m-2", "received_at": "x"})

        self.assertEqual(view, {"subject": "", "body": ""})


class SuggestionTests(unittest.TestCase):
    def test_a_local_label_answers_without_the_model(self):
        model = UncalledModel()

        result = fellowships_classify.suggest(
            NOTICE, local="rejection", classifier=model)

        self.assertEqual(result, {"outcome": "rejection", "source": "local"})
        self.assertEqual(model.calls, [])

    def test_an_unclear_reply_is_sent_redacted(self):
        model = RecordingModel({"outcome": "rejection"})

        result = fellowships_classify.suggest(
            NOTICE, unclear=True, classifier=model)

        self.assertEqual(result, {"outcome": "rejection", "source": "model"})
        self.assertEqual(model.calls, [fellowships_classify.view(NOTICE)])
        self.assertNotIn("@", json.dumps(model.calls))

    def test_a_receipt_is_never_sent_to_the_model(self):
        model = UncalledModel()

        result = fellowships_classify.suggest(NOTICE, classifier=model)

        self.assertEqual(result, {"outcome": None, "source": None})
        self.assertEqual(model.calls, [])

    def test_no_classifier_leaves_the_message_unlabelled(self):
        self.assertEqual(fellowships_classify.suggest(NOTICE, unclear=True),
                         {"outcome": None, "source": None})

    def test_a_failed_fallback_keeps_the_message_unlabelled(self):
        result = fellowships_classify.suggest(
            NOTICE, unclear=True, classifier=FailingModel())

        self.assertEqual(result, {"outcome": None, "source": "model", "failed": True})

    def test_a_label_outside_the_supported_set_is_dropped(self):
        result = fellowships_classify.suggest(
            NOTICE, unclear=True, classifier=RecordingModel({"outcome": "maybe"}))

        self.assertEqual(result, {"outcome": None, "source": "model"})

    def test_an_answer_that_is_not_an_object_is_dropped(self):
        result = fellowships_classify.suggest(
            NOTICE, unclear=True, classifier=RecordingModel("rejection"))

        self.assertEqual(result, {"outcome": None, "source": "model"})

    def test_the_model_cannot_choose_an_opportunity(self):
        model = RecordingModel({
            "outcome": "rejection",
            "opportunity": "summer-2027-eu-institute",
            "message_id": "m-1",
        })

        result = fellowships_classify.suggest(NOTICE, unclear=True, classifier=model)

        self.assertEqual(sorted(result), ["outcome", "source"])
