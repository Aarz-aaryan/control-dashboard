"""Fellowships shortlist API with cached reads and application and review writes."""
import json
import threading
import time

import fellowships
import fellowships_review
import fellowships_status

SHORTLIST_PATH = "/api/fellowships/shortlist"
STATUS_PATH = "/api/fellowships/status"
REVIEW_PATH = "/api/fellowships/review"
SOURCES = {SHORTLIST_PATH: (None, 60)}
POST_PATHS = {STATUS_PATH, REVIEW_PATH}
MAX_BODY = 4096

_lock = threading.Lock()
_cache = {}
_source_locks = {path: threading.Lock() for path in SOURCES}


def invalidate(path=SHORTLIST_PATH):
    """Drop a cached payload so a write is visible on the next read."""
    with _lock:
        _cache.pop(path, None)


def serve(handler, path):
    with _source_locks[path]:
        return _serve(handler, path)


def serve_post(handler, path):
    if path not in POST_PATHS:
        return _fail(handler, 404, "unknown Fellowships write")
    body = _body(handler)
    if body is None:
        return _fail(handler, 400, "request body must be a JSON object")
    if path == REVIEW_PATH:
        return _serve_review(handler, body)
    identifier = body.get("id")
    if identifier not in visible_ids():
        return _fail(handler, 400, "unknown opportunity: " + str(identifier))
    try:
        entry = fellowships_status.set_status(identifier, body.get("status"))
    except ValueError as error:
        return _fail(handler, 400, str(error))
    invalidate()
    response = {"ok": True, "id": identifier, "application": entry}
    handler._json(200, json.dumps(response).encode("utf-8"))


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
            record = fellowships_review.link(message_id, opportunity)
        else:
            record = fellowships_review.dismiss(message_id)
    except ValueError as error:
        return _fail(handler, 400, str(error))
    invalidate()
    response = {"ok": True, "id": message_id, "review": record}
    handler._json(200, json.dumps(response).encode("utf-8"))


def visible_ids():
    """Identifiers the tab can offer, so a write cannot invent an entry."""
    return {item["id"] for bucket in ("open", "later") for item in _payload()[bucket]}


def _serve(handler, path):
    handler._json(200, json.dumps(_payload()).encode("utf-8"))


def _payload():
    _url, ttl = SOURCES[SHORTLIST_PATH]
    now = time.time()
    with _lock:
        cached = _cache.get(SHORTLIST_PATH)
    if not cached or now - cached["fetched_at"] >= ttl:
        payload = fellowships_review.attach_review(
            fellowships_status.attach_status(fellowships.load_shortlist()))
        cached = {"payload": payload, "fetched_at": now}
        with _lock:
            _cache[SHORTLIST_PATH] = cached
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
