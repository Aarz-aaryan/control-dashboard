"""Manual application status for Fellowships entries (ticket #9).

Status is operator-owned state, so it lives in its own file. A discovery
refresh rewrites source.json; it never touches status.json. Each entry records
where the value came from: "manual" for a change made in the tab, "email" for a
matched receipt. A receipt-driven entry also keeps the matched message, so the
tab can link back to the mail that changed it, and may name the reply outcome the
message stated.
"""
import json
import os
import threading
from datetime import datetime, timezone

from fellowships import DATA_DIR_ENV, DEFAULT_DATA_DIR

STATUS_FILE = "status.json"
NOT_APPLIED = "not_applied"
APPLIED = "applied"
HEARD_BACK = "heard_back"
STATUSES = (NOT_APPLIED, APPLIED, HEARD_BACK)
REPLY_OUTCOMES = ("interview", "action_needed", "offer", "rejection")
MANUAL = "manual"
EMAIL = "email"
UNRECORDED = {"status": NOT_APPLIED, "source": None, "updated_at": None}

_lock = threading.RLock()


def status_path(data_dir=None):
    directory = os.path.expanduser(data_dir or os.environ.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR)
    return os.path.join(directory, STATUS_FILE)


def load_status(data_dir=None):
    """Return {opportunity id: entry}. A missing file means nothing is recorded."""
    path = status_path(data_dir)
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    return _entries(document)


def set_status(opportunity_id, status, data_dir=None, now=None, source=MANUAL,
               receipt=None, outcome=None):
    """Record one status change and return the stored entry.

    A malformed status file raises instead of being overwritten, so operator
    history is never silently discarded.
    """
    identifier = _identifier(opportunity_id)
    if status not in STATUSES:
        raise ValueError("status must be one of " + ", ".join(STATUSES))
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string")
    if outcome is not None and outcome not in REPLY_OUTCOMES:
        raise ValueError("outcome must be one of " + ", ".join(REPLY_OUTCOMES))
    moment = now or datetime.now(timezone.utc)
    entry = {"status": status, "source": source, "updated_at": moment.isoformat()}
    if outcome is not None:
        entry["outcome"] = outcome
    if receipt is not None:
        entry["receipt"] = _receipt(receipt)
    with _lock:
        entries = load_status(data_dir)
        entries[identifier] = entry
        _write(status_path(data_dir), entries)
    return entry


def apply_mail(opportunity_id, status, receipt, *, outcome=None, data_dir=None, now=None):
    """Apply a mail transition if it does not regress or supersede operator state."""
    with _lock:
        current = load_status(data_dir).get(opportunity_id, {})
        prior = current.get("receipt", {})
        state = current.get("status")
        if status == APPLIED and state == HEARD_BACK:
            return False
        if prior and (prior["message_id"] == receipt["message_id"] or not
                      _after(receipt["received_at"], prior["received_at"])):
            return False
        if current.get("source") == MANUAL and not (
            state == APPLIED and status == HEARD_BACK and outcome in REPLY_OUTCOMES
            and _after(receipt["received_at"], current["updated_at"])
        ):
            return False
        set_status(opportunity_id, status, data_dir=data_dir, now=now, source=EMAIL,
                   receipt=receipt, outcome=outcome)
        return True


def _after(candidate, previous):
    try:
        return datetime.fromisoformat(candidate) > datetime.fromisoformat(previous)
    except (TypeError, ValueError):
        return False


def attach_status(payload, data_dir=None):
    """Attach the recorded status to every visible entry.

    A broken status file reports status_error and leaves every entry unrecorded.
    The shortlist itself stays visible, because intake availability is separate.
    """
    try:
        entries = load_status(data_dir)
        problem = None
    except (OSError, ValueError) as error:
        entries = {}
        problem = "Application status file is invalid: " + str(error)
    payload["closed"] = [item for item in payload.get("closed", []) if item["id"] in entries]
    if "hidden" in payload:
        tracked_closed = {item["id"] for item in payload["closed"]}
        payload["hidden"] = [item for item in payload["hidden"]
                             if item["bucket"] != "closed" or item["id"] not in tracked_closed]
    for bucket in ("open", "later", "closed"):
        for item in payload.get(bucket) or []:
            recorded = entries.get(item.get("id"))
            item["application"] = dict(recorded) if recorded else dict(UNRECORDED)
    if problem:
        payload["status_error"] = problem
    return payload


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("opportunity id must be a non-empty string")
    return value


def _entries(document):
    if not isinstance(document, dict) or not isinstance(document.get("opportunities"), dict):
        raise ValueError("status file must hold an 'opportunities' object")
    entries = {}
    for identifier, entry in document["opportunities"].items():
        if not isinstance(entry, dict) or entry.get("status") not in STATUSES:
            raise ValueError("status entry for " + identifier + " has no valid status")
        source = entry.get("source")
        updated_at = entry.get("updated_at")
        if not isinstance(source, str) or not isinstance(updated_at, str):
            raise ValueError("status entry for " + identifier + " has no provenance")
        record = {"status": entry["status"], "source": source, "updated_at": updated_at}
        if "outcome" in entry:
            if entry["outcome"] not in REPLY_OUTCOMES:
                raise ValueError("status entry for " + identifier + " has no supported outcome")
            record["outcome"] = entry["outcome"]
        if "receipt" in entry:
            record["receipt"] = _receipt(entry["receipt"])
        entries[identifier] = record
    return entries


def _receipt(value):
    """Return the matched message as {message_id, link, received_at}.

    A receipt that does not name its message cannot be shown or audited, so it
    is rejected rather than stored half-formed.
    """
    if not isinstance(value, dict):
        raise ValueError("receipt must be an object")
    message_id = value.get("message_id")
    received_at = value.get("received_at")
    link = value.get("link")
    if not isinstance(message_id, str) or not message_id.strip():
        raise ValueError("receipt must name its message")
    if not isinstance(received_at, str) or not received_at.strip():
        raise ValueError("receipt must name when the message arrived")
    if link is not None and not isinstance(link, str):
        raise ValueError("receipt link must be a string")
    return {"message_id": message_id, "link": link, "received_at": received_at}


def _write(path, entries):
    """Write atomically: unique tmp name per process, then a POSIX rename."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    document = {"version": 1, "opportunities": entries}
    tmp = path + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
