"""Email receipts for Fellowships applications (ticket #10).

The tab keeps operator status apart from discovery data (ticket #9). This module
adds the inbox half. A read-only mailbox adapter is injected by the caller, only
messages that arrive after the last check are read, and only an explicit receipt
from the opportunity's own mail domain changes a status.

Nothing here sends, moves, labels or deletes mail. The adapter is only ever asked
for messages, so a poll cannot change a mailbox. HTTPS links alone reach the tab;
the display layer drops any other scheme.
"""
import json
import os
import re
import threading
from datetime import datetime, timezone
from urllib.parse import urlsplit

import fellowships
import fellowships_status

CHECKPOINT_FILE = "mail.json"
EMAIL_SOURCE = "email"

RECEIPT_PHRASES = (
    "application received",
    "application has been received",
    "application was received",
    "application submitted",
    "application has been submitted",
    "we have received your application",
    "we received your application",
    "thank you for applying",
    "thanks for applying",
)

DECISION_PHRASES = (
    "interview",
    "shortlist",
    "waiting list",
    "waitlist",
    "offer",
    "regret",
    "unsuccessful",
    "not been selected",
    "rejected",
    "decline",
)

_DOMAIN = re.compile(r"[a-z0-9.-]+$")

_lock = threading.Lock()


def checkpoint_path(data_dir=None):
    directory = os.path.expanduser(
        data_dir or os.environ.get(fellowships.DATA_DIR_ENV) or fellowships.DEFAULT_DATA_DIR)
    return os.path.join(directory, CHECKPOINT_FILE)


def load_checkpoint(data_dir=None):
    """Return {cursor, messages}. A missing file means nothing was read yet."""
    path = checkpoint_path(data_dir)
    if not os.path.isfile(path):
        return {"cursor": None, "messages": {}}
    with open(path, encoding="utf-8") as handle:
        return _checkpoint(json.load(handle))


def seed_checkpoint(cursor, message_id=None, data_dir=None):
    """Start the checkpoint at one known point so the first run reads only new mail.

    The anchor message is recorded as skipped: it waited in the mailbox before the
    intake started, so it must never move a status. An empty label has no anchor
    message, so it records the start watermark alone: the cursor is then a whole
    UTC second, and an arrival in that same second still comes back next time.
    Later runs read from the cursor on. An existing cursor is never overwritten.
    """
    if not isinstance(cursor, str) or not cursor.strip():
        raise ValueError("a checkpoint cursor must be a timestamp")
    if message_id is not None and (not isinstance(message_id, str) or not message_id.strip()):
        raise ValueError("a checkpoint must name its anchor message")
    with _lock:
        current = load_checkpoint(data_dir)
        if current["cursor"] is not None:
            return current
        messages = {}
        if message_id is not None:
            messages[message_id] = {"received_at": cursor, "outcome": "skipped"}
        seeded = {"cursor": cursor, "messages": messages}
        _write(checkpoint_path(data_dir), seeded)
        return seeded


def run_intake(adapter, data_dir=None, now=None):
    """Read new messages once and apply the explicit receipts among them.

    Returns a report of what happened to each message, so an operator can see
    why a status did not change. A malformed checkpoint raises instead of being
    overwritten.
    """
    moment = now or datetime.now(timezone.utc)
    with _lock:
        checkpoint = load_checkpoint(data_dir)
        messages = adapter.fetch_messages(since=checkpoint["cursor"])
        items = _visible_items(moment, data_dir)
        results = []
        cursor = checkpoint["cursor"]
        for message in _ordered(messages):
            identifier = message["id"]
            received_at = message["received_at"]
            cursor = received_at if cursor is None else max(cursor, received_at)
            if identifier in checkpoint["messages"]:
                continue
            result = _handle(message, items, moment, data_dir)
            results.append(result)
            checkpoint["messages"][identifier] = {
                "received_at": received_at,
                "outcome": result["outcome"],
            }
        if results:
            _write(checkpoint_path(data_dir), {"cursor": cursor,
                                               "messages": checkpoint["messages"]})
        return {"checked_at": moment.isoformat(), "results": results}


def _handle(message, items, moment, data_dir):
    identifier = message["id"]
    if not _is_receipt(message):
        return {"message_id": identifier, "outcome": "ignored", "opportunities": []}
    candidates = _candidates(items, _sender_domain(message.get("sender")))
    if not candidates:
        return {"message_id": identifier, "outcome": "unmatched", "opportunities": []}
    if len(candidates) > 1:
        return {"message_id": identifier, "outcome": "ambiguous", "opportunities": candidates}
    opportunity = candidates[0]
    recorded = next((item["application"] for item in items if item["id"] == opportunity), None)
    if recorded and recorded.get("source") == fellowships_status.MANUAL:
        return {"message_id": identifier, "outcome": "preserved", "opportunities": candidates}
    fellowships_status.set_status(
        opportunity, fellowships_status.APPLIED, data_dir=data_dir, now=moment,
        source=EMAIL_SOURCE, receipt=_receipt(message))
    return {"message_id": identifier, "outcome": "applied", "opportunities": candidates}


def _visible_items(now, data_dir):
    """Return the open and later entries, with their recorded status attached."""
    payload = fellowships_status.attach_status(fellowships.load_shortlist(now=now), data_dir)
    items = []
    for bucket in ("open", "later"):
        items.extend(payload.get(bucket) or [])
    return items


def _candidates(items, sender_domain):
    """Return the visible opportunities the sender's domain names, in tab order.

    An exact host match is the strongest signal. Only when no host matches does a
    parent domain count, and a parent that covers several intakes stays ambiguous
    so a shared relay cannot mark the wrong application.
    """
    if not sender_domain:
        return []
    hosts = [(item["id"], _host(item.get("official_url"))) for item in items]
    exact = [identifier for identifier, host in hosts if host == sender_domain]
    if exact:
        return exact
    suffix = "." + sender_domain
    return [identifier for identifier, host in hosts if host and host.endswith(suffix)]


def _sender_domain(sender):
    """Return the bare domain of a sender, named or as a plain address.

    A mailbox adapter may hand back the header as displayed, such as
    "Fellowships Office <fellowships@research.example.org>".
    """
    if not isinstance(sender, str):
        return None
    address = sender.strip()
    if "<" in address and ">" in address:
        address = address[address.index("<") + 1:address.index(">")]
    address = address.rsplit("@", 1)[-1].strip().lower()
    match = _DOMAIN.search(address)
    return match.group(0).strip(".") if match else None


def _host(url):
    if not isinstance(url, str) or not url:
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _is_receipt(message):
    text = ((message.get("subject") or "") + "\n" + (message.get("body") or "")).lower()
    if any(phrase in text for phrase in DECISION_PHRASES):
        return False
    return any(phrase in text for phrase in RECEIPT_PHRASES)


def _receipt(message):
    link = message.get("link")
    return {
        "message_id": message["id"],
        "link": link if isinstance(link, str) and link else None,
        "received_at": message["received_at"],
    }


def _ordered(messages):
    """Return the messages oldest first, so the newest receipt for an entry wins."""
    rows = []
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("message must be an object")
        identifier = message.get("id")
        received_at = message.get("received_at")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("message must carry an id")
        if not isinstance(received_at, str) or not received_at.strip():
            raise ValueError("message " + identifier + " must carry received_at")
        rows.append(message)
    return sorted(rows, key=lambda message: (message["received_at"], message["id"]))


def _checkpoint(document):
    if not isinstance(document, dict):
        raise ValueError("mail checkpoint must be an object")
    cursor = document.get("cursor")
    messages = document.get("messages", {})
    if cursor is not None and not isinstance(cursor, str):
        raise ValueError("mail checkpoint cursor must be a string")
    if not isinstance(messages, dict):
        raise ValueError("mail checkpoint must hold a 'messages' object")
    for identifier, record in messages.items():
        if not isinstance(record, dict) or not isinstance(record.get("received_at"), str):
            raise ValueError("mail checkpoint entry for " + identifier + " is invalid")
    return {"cursor": cursor,
            "messages": {identifier: {"received_at": record["received_at"],
                                     "outcome": record.get("outcome")}
                         for identifier, record in messages.items()}}


def _write(path, document):
    """Write atomically: unique tmp name per process, then a POSIX rename."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    body = {"version": 1, "cursor": document["cursor"], "messages": document["messages"]}
    tmp = path + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(body, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
