"""Read-only Fellowships shortlist API with bounded caching."""
import json
import threading
import time

import fellowships

SHORTLIST_PATH = "/api/fellowships/shortlist"
SOURCES = {SHORTLIST_PATH: (None, 60)}

_lock = threading.Lock()
_cache = {}
_source_locks = {path: threading.Lock() for path in SOURCES}


def serve(handler, path):
    with _source_locks[path]:
        return _serve(handler, path)


def _serve(handler, path):
    _url, ttl = SOURCES[path]
    now = time.time()
    with _lock:
        cached = _cache.get(path)
    if not cached or now - cached["fetched_at"] >= ttl:
        cached = {"payload": fellowships.load_shortlist(), "fetched_at": now}
        with _lock:
            _cache[path] = cached
    handler._json(200, json.dumps(cached["payload"]).encode("utf-8"))
