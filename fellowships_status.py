"""Manual application status for Fellowships entries (ticket #9).

Status is operator-owned state, so it lives in its own file. A discovery
refresh rewrites source.json; it never touches status.json. Each entry records
where the value came from: "manual" for a change made in the tab today, an
email-driven source name later.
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
MANUAL = "manual"
UNRECORDED = {"status": NOT_APPLIED, "source": None, "updated_at": None}

_lock = threading.Lock()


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


def set_status(opportunity_id, status, data_dir=None, now=None, source=MANUAL):
    """Record one status change and return the stored entry.

    A malformed status file raises instead of being overwritten, so operator
    history is never silently discarded.
    """
    identifier = _identifier(opportunity_id)
    if status not in STATUSES:
        raise ValueError("status must be one of " + ", ".join(STATUSES))
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string")
    moment = now or datetime.now(timezone.utc)
    entry = {"status": status, "source": source, "updated_at": moment.isoformat()}
    with _lock:
        entries = load_status(data_dir)
        entries[identifier] = entry
        _write(status_path(data_dir), entries)
    return entry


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
    for bucket in ("open", "later"):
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
        entries[identifier] = {"status": entry["status"], "source": source, "updated_at": updated_at}
    return entries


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
