"""Needs review for unclear Fellowships mail (ticket #12).

A message with an uncertain match or meaning changes no status. It waits in
Needs review with candidate intakes and an optional outcome suggestion. The
operator links one intake or dismisses the message. Linking changes application
status only when local processing identified a receipt or substantive reply.

The store keeps no raw email text: it holds the message identifier, its HTTPS
link, the arrival time, the kind, the candidate intakes and the label. A broken
file raises instead of being overwritten, as the checkpoint does.
"""
import json
import os
import threading
from datetime import datetime, timezone

import fellowships
import fellowships_status

REVIEW_FILE = "review.json"
NEEDS_REVIEW = "needs_review"
LINKED = "linked"
DISMISSED = "dismissed"
STATES = (NEEDS_REVIEW, LINKED, DISMISSED)
RECEIPT = "receipt"
REPLY = "reply"
UNCLEAR = "unclear"
KINDS = (RECEIPT, REPLY, UNCLEAR)

_lock = threading.Lock()


def review_path(data_dir=None):
    directory = os.path.expanduser(
        data_dir or os.environ.get(fellowships.DATA_DIR_ENV) or fellowships.DEFAULT_DATA_DIR)
    return os.path.join(directory, REVIEW_FILE)


def load_review(data_dir=None):
    """Return {messages}. A missing file means nothing waits for review."""
    path = review_path(data_dir)
    try:
        with open(path, encoding="utf-8") as handle:
            return _document(json.load(handle))
    except FileNotFoundError:
        return {"messages": {}}


def hold(message, candidates, kind, suggestion=None, data_dir=None):
    """Keep an unclear message for review and return its record.

    A message that is already held is returned untouched, so a redelivered
    message cannot rewrite the record the operator is looking at.
    """
    identifier = _text_field(message, "id", "a held message must carry an id")
    received_at = _text_field(message, "received_at",
                              "a held message must carry received_at")
    if kind not in KINDS:
        raise ValueError("a held message must have a valid kind")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("a held message must name at least one opportunity")
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("a held message must name valid opportunities")
    with _lock:
        document = load_review(data_dir)
        existing = document["messages"].get(identifier)
        if existing:
            return dict(existing)
        record = {
            "message_id": identifier,
            "link": _link(message.get("link")),
            "received_at": received_at,
            "kind": kind,
            "candidates": list(candidates),
            "state": NEEDS_REVIEW,
        }
        _label(record, suggestion)
        document["messages"][identifier] = record
        _write(review_path(data_dir), document)
        return dict(record)


def pending(data_dir=None):
    """Return the records that still wait for review, oldest arrival first."""
    records = [record for record in load_review(data_dir)["messages"].values()
               if record["state"] == NEEDS_REVIEW]
    records.sort(key=lambda record: (record["received_at"], record["message_id"]))
    return [dict(record) for record in records]


def attach_review(payload, data_dir=None):
    """Attach the records that still wait for review to a shortlist payload.

    A broken review file reports review_error and leaves the shortlist visible,
    because intake availability is separate from review state.
    """
    try:
        records = pending(data_dir)
        problem = None
    except (OSError, ValueError):
        records = []
        problem = "Review state is unreadable or invalid."
    payload["review"] = records
    if problem:
        payload["review_error"] = problem
    return payload


def link(message_id, opportunity, data_dir=None, now=None):
    """Link the email and apply only the status and label read locally."""
    if not isinstance(opportunity, str) or not opportunity.strip():
        raise ValueError("a link must name one opportunity")
    moment = now or datetime.now(timezone.utc)
    with _lock:
        document = load_review(data_dir)
        record = _waiting(document, message_id)
        if record["kind"] == REPLY:
            status = fellowships_status.HEARD_BACK
            outcome = record.get("suggestion") if record.get("suggestion_source") == "local" else None
        elif record["kind"] == RECEIPT:
            status = fellowships_status.APPLIED
            outcome = None
        else:
            status = None
        if status is not None:
            fellowships_status.set_status(
                opportunity, status, data_dir=data_dir, now=moment,
                source=fellowships_status.EMAIL, receipt=_receipt(record), outcome=outcome)
        record["state"] = LINKED
        record["opportunity"] = opportunity
        record["resolved_at"] = moment.isoformat()
        _write(review_path(data_dir), document)
        return dict(record)


def dismiss(message_id, data_dir=None, now=None):
    """Close a held message without touching any application status."""
    moment = now or datetime.now(timezone.utc)
    with _lock:
        document = load_review(data_dir)
        record = _waiting(document, message_id)
        record["state"] = DISMISSED
        record["resolved_at"] = moment.isoformat()
        _write(review_path(data_dir), document)
        return dict(record)


def _waiting(document, message_id):
    record = document["messages"].get(message_id)
    if not record or record["state"] != NEEDS_REVIEW:
        raise ValueError("message is not waiting for review: " + str(message_id))
    return record


def _receipt(record):
    return {"message_id": record["message_id"], "link": record["link"],
            "received_at": record["received_at"]}


def _label(record, suggestion):
    if not isinstance(suggestion, dict):
        return
    outcome = suggestion.get("outcome")
    if outcome in fellowships_status.REPLY_OUTCOMES:
        record["suggestion"] = outcome
        record["suggestion_source"] = suggestion.get("source")
    if suggestion.get("failed"):
        record["fallback_failed"] = True


def _link(value):
    if isinstance(value, str) and value.lower().startswith("https://"):
        return value
    return None


def _text_field(document, key, message):
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)
    return value


def _document(document):
    if not isinstance(document, dict):
        raise ValueError("review file must be an object")
    messages = document.get("messages")
    if not isinstance(messages, dict):
        raise ValueError("review file must hold a 'messages' object")
    records = {}
    for identifier, record in messages.items():
        if not isinstance(record, dict):
            raise ValueError("review entry for " + str(identifier) + " is invalid")
        if record.get("message_id") != identifier:
            raise ValueError("review entry for " + str(identifier) + " names another message")
        if record.get("state") not in STATES:
            raise ValueError("review entry for " + str(identifier) + " has no valid state")
        if record.get("kind") not in KINDS:
            raise ValueError("review entry for " + str(identifier) + " has no valid kind")
        if not isinstance(record.get("received_at"), str):
            raise ValueError("review entry for " + str(identifier) + " has no arrival time")
        candidates = record.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("review entry for " + str(identifier) + " names no opportunities")
        records[identifier] = dict(record)
    return {"messages": records}


def _write(path, document):
    """Write atomically: unique tmp name per process, then a POSIX rename."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    body = {"version": 1, "messages": document["messages"]}
    tmp = path + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(body, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
