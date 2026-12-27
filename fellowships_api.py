"""Read-only Fellowships routes with bounded caching."""
import json
import threading
import time

import fellowships
import fellowships_discovery

SHORTLIST_PATH = "/api/fellowships/shortlist"
DISCOVERY_PATH = "/api/fellowships/discovery"

# Each route is a loader plus a time to live in seconds. A loader only reads
# saved files, so a dashboard request never runs a discovery pass.
SOURCES = {
    SHORTLIST_PATH: (fellowships.load_shortlist, 60),
    DISCOVERY_PATH: (fellowships_discovery.load_discovery_document, 60),
}

_lock = threading.Lock()
_cache = {}
_source_locks = {path: threading.Lock() for path in SOURCES}


def serve(handler, path):
    with _source_locks[path]:
        return _serve(handler, path)


def _serve(handler, path):
    loader, ttl = SOURCES[path]
    now = time.time()
    with _lock:
        cached = _cache.get(path)
    if not cached or now - cached["fetched_at"] >= ttl:
        cached = {"payload": loader(), "fetched_at": now}
        with _lock:
            _cache[path] = cached
    handler._json(200, json.dumps(cached["payload"]).encode("utf-8"))
