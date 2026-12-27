"""Find candidate source URLs for one public fellowship requirement."""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.client import HTTPException
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fellowships_discovery import MAX_BYTES, TIMEOUT, load_discovery

SEARXNG_URL_ENV = "FELLOWSHIPS_SEARXNG_URL"
TOPICS = {
    "citizenship": "eligibility citizenship",
    "graduation-year": "eligibility graduation year",
    "enrollment": "eligibility enrollment",
    "work-authorization": "eligibility work authorization",
}
MAX_RESULTS = 10


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_url(url):
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http", "https") and bool(parts.hostname)
                and parts.username is None and parts.port != 0)
    except ValueError:
        return False


def _search(endpoint, title, topic, http_open):
    title = title.replace('"', ' ')
    query = f'"{title}" {TOPICS[topic]}'
    url = endpoint + "?" + urlencode({"q": query, "format": "json"})
    request = Request(url, headers={"Accept": "application/json"})
    with http_open(request, timeout=TIMEOUT) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("missing results list")
    urls = []
    for result in payload["results"]:
        url = result.get("url") if isinstance(result, dict) else None
        if _http_url(url) and url not in urls:
            urls.append(url)
            if len(urls) == MAX_RESULTS:
                break
    return urls, bool(payload.get("unresponsive_engines"))


def search_endpoint():
    endpoint = os.environ.get(SEARXNG_URL_ENV, "")
    if not _http_url(endpoint) or "?" in endpoint or "#" in endpoint:
        raise ValueError(f"set {SEARXNG_URL_ENV} to the SearXNG search endpoint")
    return endpoint


def search_public(title, topic, *, http_open=None):
    """Search for public terms only; return candidate URLs and degradation flag."""
    return _search(search_endpoint(), title, topic, http_open or build_opener(NoRedirect()).open)


def main(argv=None, *, http_open=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir")
    parser.add_argument("lead_id", help="ID from discovery.json (not a roundup)")
    parser.add_argument("topic", choices=TOPICS)
    args = parser.parse_args(argv)

    endpoint = os.environ.get(SEARXNG_URL_ENV, "")
    if not _http_url(endpoint) or "?" in endpoint or "#" in endpoint:
        print(f"research: set {SEARXNG_URL_ENV} to the SearXNG search endpoint", file=sys.stderr)
        return 2
    try:
        document = load_discovery(args.data_dir)
    except (OSError, ValueError):
        print("research: cannot read discovery.json", file=sys.stderr)
        return 2
    matches = [lead for lead in (document or {}).get("leads", []) if lead["id"] == args.lead_id]
    title = matches[0].get("program") if len(matches) == 1 else None
    title = " ".join(title.split()) if isinstance(title, str) else ""
    if not title or len(title) > 300:
        print("research: expected one discovery lead with a public title of 1–300 characters", file=sys.stderr)
        return 2

    try:
        urls, degraded = search_public(title, args.topic, http_open=http_open)
    except (OSError, ValueError, HTTPException, RecursionError):
        print("research: SearXNG request failed or returned invalid JSON", file=sys.stderr)
        return 1
    if degraded:
        print("research: SearXNG reports unresponsive engines; results can be incomplete", file=sys.stderr)
    print(json.dumps({"source_urls": urls}, indent=2))
    return 0 if urls else 1


if __name__ == "__main__":
    sys.exit(main())
