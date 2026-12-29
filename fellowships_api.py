"""Fellowships API with cached shortlist and discovery reads and application writes."""
from datetime import datetime
import json
import os
import threading
import time

import fellowships
import fellowships_discovery
import fellowships_mail
import fellowships_mail_proton as proton
import fellowships_nextcloud
import fellowships_review
import fellowships_status

SHORTLIST_PATH = "/api/fellowships/shortlist"
DISCOVERY_PATH = "/api/fellowships/discovery"
STATUS_PATH = "/api/fellowships/status"
REVIEW_PATH = "/api/fellowships/review"
HISTORY_PATH = "/api/fellowships/history"
POST_PATHS = {STATUS_PATH, REVIEW_PATH, HISTORY_PATH}
MAX_BODY = 4096

# Each read route loads saved files only, with a cache lifetime in seconds.
SOURCES = {
    SHORTLIST_PATH: (fellowships.load_shortlist, 60),
    DISCOVERY_PATH: (fellowships_discovery.load_discovery_document, 60),
}

_lock = threading.Lock()
_cache = {}
_generation = dict.fromkeys(SOURCES, 0)
_source_locks = {path: threading.Lock() for path in SOURCES}


def invalidate(path=SHORTLIST_PATH):
    """Drop a cached payload so a write is visible on the next read."""
    with _lock:
        _cache.pop(path, None)
        _generation[path] += 1


def serve(handler, path):
    with _source_locks[path]:
        return _serve(handler, path)


def serve_post(handler, path):
    if path == STATUS_PATH and os.environ.get('FELLOWSHIPS_NEXTCLOUD_CONFIG'):
        return _fail(handler, 409, "Edit application status in the Fellowships table in Nextcloud.")
    if path not in POST_PATHS:
        return _fail(handler, 404, "unknown Fellowships write")
    body = _body(handler)
    if body is None:
        return _fail(handler, 400, "request body must be a JSON object")
    if path == REVIEW_PATH:
        return _serve_review(handler, body)
    if path == HISTORY_PATH:
        return _serve_history(handler, body)
    identifier = body.get("id")
    if not isinstance(identifier, str) or identifier not in visible_ids():
        return _fail(handler, 400, "unknown opportunity: " + str(identifier))
    try:
        with fellowships_mail.intake_lock():
            entry = fellowships_status.set_status(identifier, body.get("status"))
    except ValueError as error:
        return _fail(handler, 400, str(error))
    invalidate()
    response = {"ok": True, "id": identifier, "application": entry}
    handler._json(200, json.dumps(response).encode("utf-8"))


def _serve_history(handler, body):
    """Accept an intake id only. The private source controls the search phrase."""
    identifier = body.get("id")
    if set(body) != {"id"} or not isinstance(identifier, str) or not identifier.strip():
        return _fail(handler, 400, "History lookup requires one opportunity id and no search terms.")
    item = next((item for item in _items(fellowships_status.attach_status(fellowships.load_shortlist()))
                 if item["id"] == identifier), None)
    if item is None:
        return _fail(handler, 400, "Unknown opportunity.")
    session = _history_session()
    subject = item["mail_history_subject"]
    if not session or not subject:
        return _fail(handler, 409, "Past email lookup is not configured for this intake.")
    try:
        label = os.environ.get(proton.LABEL_ENV) or proton.DEFAULT_LABEL
        adapter = proton.ProtonInbox(proton.proton_client(session), label=label)
        report = fellowships_mail.run_history(adapter, identifier, subject)
    except Exception:
        # Provider errors can contain private mailbox details. Do not return them.
        return _fail(handler, 502, "Past email lookup did not complete. Refresh the shortlist before retrying.")
    finally:
        invalidate()
    outcomes = [result["outcome"] for result in report["results"]]
    response = {"ok": True, "matched": len(outcomes) + report["duplicates"],
                "updated": outcomes.count("applied") + outcomes.count("replied"),
                "review": outcomes.count("ambiguous"), "preserved": outcomes.count("preserved"),
                "duplicates": report["duplicates"]}
    return handler._json(200, json.dumps(response).encode("utf-8"))


def _history_session():
    # An implicit ProtonLite default session is not an opt-in for dashboard history.
    return os.environ.get(proton.SESSION_ENV, "").strip()


def _items(payload):
    return payload["open"] + payload["later"] + payload["closed"]


def _serve_review(handler, body):
    """Settle one held message: link it to one intake, or dismiss it."""
    action = body.get("action")
    if action not in ("link", "dismiss"):
        return _fail(handler, 400, "action must be 'link' or 'dismiss'")
    message_id = body.get("id")
    if not isinstance(message_id, str) or not message_id.strip():
        return _fail(handler, 400, "a review action must name one message")
    try:
        if action == "link":
            opportunity = body.get("opportunity")
            if not isinstance(opportunity, str) or opportunity not in visible_ids():
                return _fail(handler, 400, "unknown opportunity")
            with fellowships_mail.intake_lock():
                record = fellowships_review.link(message_id, opportunity)
        else:
            with fellowships_mail.intake_lock():
                record = fellowships_review.dismiss(message_id)
    except ValueError as error:
        return _fail(handler, 400, str(error))
    invalidate()
    response = {"ok": True, "id": message_id, "review": record}
    handler._json(200, json.dumps(response).encode("utf-8"))


def visible_ids():
    """Identifiers the tab can offer, so a write cannot invent an entry."""
    with _source_locks[SHORTLIST_PATH]:
        return {item["id"] for item in _items(_payload(SHORTLIST_PATH))}


def _serve(handler, path):
    handler._json(200, json.dumps(_payload(path)).encode("utf-8"))


def _payload(path=SHORTLIST_PATH):
    loader, ttl = SOURCES[path]
    now = time.time()
    with _lock:
        cached = _cache.get(path)
        generation = _generation[path]
    if not cached or now >= cached["expires_at"]:
        payload = loader()
        expires_at = now + ttl
        if path == SHORTLIST_PATH:
            payload = fellowships_review.attach_review(fellowships_status.attach_status(payload))
            config = os.environ.get('FELLOWSHIPS_NEXTCLOUD_CONFIG')
            if config:
                try:
                    tracker = fellowships_nextcloud.dashboard(config)
                    explanations = {item['id']: item['score_explanation'] for item in _items(payload)}
                    for row in tracker['rows']:
                        row['Fit explanation'] = explanations.get(row[fellowships_nextcloud.KEY], '')
                    payload['nextcloud'] = tracker
                except (OSError, ValueError, KeyError, TypeError):
                    payload['nextcloud'] = {'status': 'unavailable'}
            enabled = bool(_history_session())
            for item in _items(payload):
                item["history_available"] = bool(item.pop("mail_history_subject")) and enabled
                if item.get("application_window") == "closed":
                    continue
                for field, offset in (("deadline_at", 0), ("reviewed_at", fellowships.REVIEW_MAX_AGE.total_seconds())):
                    if item.get(field):
                        expires_at = min(expires_at, datetime.fromisoformat(item[field]).timestamp() + offset)
        cached = {"payload": payload, "expires_at": expires_at}
        with _lock:
            if _generation[path] == generation:
                _cache[path] = cached
    return cached["payload"]


def _body(handler):
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        return None
    if length <= 0 or length > MAX_BODY:
        return None
    try:
        document = json.loads(handler.rfile.read(length).decode("utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def _fail(handler, code, message):
    return handler._json(code, json.dumps({"ok": False, "error": message}).encode("utf-8"))
