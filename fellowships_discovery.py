"""Read three public discovery sources and save leads for manual review."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

import fellowships

DISCOVERY_FILE = "discovery.json"
APPROVALS = "verification-approvals.json"
OPENLAB_URL = ('https://jobs.smartrecruiters.com/CERN/'
               '744000159596524-cern-openlab-summer-student-programme-2027')
OPENLAB_TITLE = 'CERN OPENLAB Summer Student Programme 2027'
TIMEOUT = 20
MAX_BYTES = 2_000_000
MAX_ITEMS = 100
MAX_ORGANIZER_LINKS = 8
SOURCES = {
    "profellow": {
        "name": "ProFellow", "domain": "profellow.com",
        "listing_url": "https://www.profellow.com/fellowships/feed/",
    },
    "opportunity_desk": {
        "name": "Opportunity Desk", "domain": "opportunitydesk.org",
        "listing_url": "https://opportunitydesk.org/category/fellowships/feed/",
    },
    "pathways_to_science": {
        "name": "PathwaysToScience", "domain": "pathwaystoscience.org",
        "listing_url": "https://www.pathwaystoscience.org/programs.aspx?"
                       "d=GEN-_General%20Programs%20(All)&submit=y&sort=region",
    },
}
SEASON = re.compile(r"\b(spring|summer|autumn|fall|winter)\s+(20\d{2})\b", re.I)
ROLLING = re.compile(r"\brolling\b", re.I)
MONTHS = "January February March April May June July August September October November December".split()
DEADLINE = re.compile(
    r"\bDeadline:\s*(\d{4}-\d{2}-\d{2}|(" + "|".join(MONTHS) + r") (\d{1,2}), (20\d{2}))\b",
    re.I,
)


def _on_source(url, domain):
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.username is None and parts.password is None
                and parts.port in (None, 443)
                and parts.hostname in (domain, "www." + domain))
    except ValueError:
        return False


class _SourceRedirect(HTTPRedirectHandler):
    def __init__(self, domain):
        self.domain = domain

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _on_source(newurl, self.domain):
            raise ValueError("listing redirected outside its HTTPS source")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(url):
    """Fetch a configured endpoint; do not follow links out of the source."""
    source = next((item for item in SOURCES.values() if item["listing_url"] == url), None)
    if source is None:
        raise ValueError("not a configured discovery endpoint")
    request = Request(url, headers={"User-Agent": "PiMonitor/1.0 (fellowship discovery)"})
    with build_opener(_SourceRedirect(source["domain"])).open(request, timeout=TIMEOUT) as response:
        raw = response.read(MAX_BYTES + 1)
        charset = response.headers.get_content_charset() or "utf-8"
    if len(raw) > MAX_BYTES:
        raise ValueError("listing is larger than the discovery limit")
    try:
        return raw.decode(charset, "replace")
    except LookupError as error:
        raise ValueError("listing uses an unknown character encoding") from error


def replay_fetch(directory):
    paths = {spec["listing_url"]: Path(directory) / f"{name}.html" for name, spec in SOURCES.items()}

    def fetch(url):
        return paths[url].read_text(encoding="utf-8")

    return fetch


def _text(value):
    return " ".join(value.split())


def organizer_location(url):
    """Return the host and literal path of a canonical non-aggregator posting URL."""
    match = re.fullmatch(
        r'https://([a-z0-9-]+(?:\.[a-z0-9-]+)+)(/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*/?)', url,
    ) if isinstance(url, str) else None
    if not match:
        return None
    host, path = match.groups()
    if any(part in {'.', '..'} for part in path.split('/')):
        return None
    if any(host == spec['domain'] or host.endswith('.' + spec['domain']) for spec in SOURCES.values()):
        return None
    return host, path


class _OrganizerLinks(HTMLParser):
    """Collect literal HTTPS links supplied in the feed, without following them."""

    def __init__(self, url):
        super().__init__()
        self.urls = [url] if organizer_location(url) else []

    def handle_starttag(self, tag, attrs):
        # Keep one extra link so verification can reject overflow instead of truncating the choices.
        if tag != 'a' or len(self.urls) > MAX_ORGANIZER_LINKS:
            return
        hrefs = [value for name, value in attrs if name == 'href']
        if len(hrefs) == 1 and organizer_location(hrefs[0]) and hrefs[0] not in self.urls:
            self.urls.append(hrefs[0])


def _rss(name, page):
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", page, re.I):
        raise ValueError("unsupported declaration in RSS")
    channel = ElementTree.fromstring(page).find("channel")
    if channel is None:
        raise ValueError("expected an RSS channel")
    for item in channel.findall("item")[:MAX_ITEMS]:
        title = _text(unescape(item.findtext("title", "")))
        url = item.findtext("link", "").strip()
        if title and (_on_source(url, SOURCES[name]["domain"])
                      or (name == "opportunity_desk" and organizer_location(url))):
            description = item.findtext("description", "")
            links = _OrganizerLinks(url)
            if name == "opportunity_desk":
                for markup in (description, item.findtext('{http://purl.org/rss/1.0/modules/content/}encoded', '')):
                    links.feed(markup)
                    links.close()
                    links.reset()
            yield title, url, description, links.urls


class _PathwaysResults(HTMLParser):
    """Read organization headings and the first program hub link in each row."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self.depth = 0
        self.row_depth = None
        self.field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div":
            self.depth += 1
            if "progigert" in (attrs.get("class") or "").split():
                self.rows.append({"organisation": [], "title": [], "href": ""})
                self.row_depth = self.depth
                self.field = None
        if self.row_depth is None:
            return
        if tag == "h2":
            self.field = "organisation"
        if tag == "a" and not self.rows[-1]["href"]:
            self.rows[-1]["href"] = attrs.get("href") or ""
            self.field = "title"

    def handle_endtag(self, tag):
        if tag in ("a", "h2"):
            self.field = None
        if tag == "div":
            if self.row_depth == self.depth:
                self.row_depth = None
                self.field = None
            self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        if self.field:
            self.rows[-1][self.field].append(data)


def _pathways(page):
    parser = _PathwaysResults()
    parser.feed(page)
    parser.close()
    source = SOURCES["pathways_to_science"]
    organisation = ""
    for row in parser.rows:
        heading = _text("".join(row["organisation"]))
        if heading:
            organisation = heading
        title = _text("".join(row["title"]))
        if not title or not row["href"]:
            continue
        url = urljoin(source["listing_url"], row["href"])
        if not _on_source(url, source["domain"]):
            continue
        parts = urlsplit(url)
        if parts.path.lower() == "/programhub.aspx" and parse_qs(parts.query).get("sort"):
            yield _lead("pathways_to_science", title, url, organisation=organisation)


def _deadline_hint(description):
    # Only read a labelled date at the start of a description. Other dates can
    # be publication dates, dates of work, or deadlines for different intakes.
    match = DEADLINE.match(unescape(description).strip())
    if match is None:
        return None
    try:
        if not match[2]:
            return date.fromisoformat(match[1]).isoformat()
        return date(int(match[4]), MONTHS.index(match[2].title()) + 1, int(match[3])).isoformat()
    except ValueError:
        return None


def _lead(source, title, url, description="", organisation=""):
    match = SEASON.search(title)
    intake = None
    key = "unknown"
    if match:
        season = match[1].lower().replace("fall", "autumn")
        intake = {"season": season, "year": int(match[2])}
        key = f"{season}-{match[2]}"
        name = SEASON.sub(" ", title)
    elif ROLLING.search(title):
        intake = {"rolling": True}
        key = "rolling"
        name = ROLLING.sub(" ", title)
    else:
        name = title
    program_key = re.sub(r"[^\w]+", "-", name.casefold()).strip("-")
    return {
        "id": f"{program_key}--{key}", "program": title, "program_key": program_key,
        "organisation": organisation, "source": source, "sources": [source],
        "source_urls": [url], "intake": intake, "intake_key": key,
        "deadline": _deadline_hint(description), "conflicts": [],
    }


def _combine(entry, other):
    for key in ("sources", "source_urls", "organizer_urls"):
        values = entry.get(key, []) + other.get(key, [])
        if values:
            entry[key] = list(dict.fromkeys(values))
    if not entry["organisation"]:
        entry["organisation"] = other.get("organisation", "")
    if not entry["deadline"]:
        entry["deadline"] = other.get("deadline")
    elif other.get("deadline") and entry["deadline"] != other["deadline"]:
        entry["conflicts"] = ["listing deadlines disagree"]


def _approved_openlab(data_dir):
    try:
        approvals = json.loads((_data_dir(data_dir) / APPROVALS).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    if isinstance(approvals, dict) and approvals.get(fellowships.OPENLAB_ID) == {'official': OPENLAB_URL}:
        # This is a pointer to the approved source, not an assertion about its current contents.
        return dict(_lead('cern_openlab', OPENLAB_TITLE, OPENLAB_URL, organisation='CERN'),
                    id=fellowships.OPENLAB_ID, program_key='cern-openlab',
                    intake={'season': 'summer', 'year': 2027}, intake_key='summer-2027')
    return None


def discover(fetch=None, previous=None, now=None, *, official_lead=None):
    """Return one discovery document without changing private files."""
    now = now or datetime.now(timezone.utc)
    today = now.date()
    fetch = fetch or fetch_page
    window = fellowships.priority_intake(today)
    stamp = now.isoformat()
    previous = previous or {}
    sources, merged = {}, {}
    roundups = previous.get("roundups", [])
    for name, spec in SOURCES.items():
        try:
            page = fetch(spec["listing_url"])
            if name == "pathways_to_science":
                items = list(_pathways(page))[:MAX_ITEMS]
            elif name == "opportunity_desk":
                items = []
                for title, url, description, links in _rss(name, page):
                    lead = _lead(name, title, url, description)
                    if links:
                        lead['organizer_urls'] = links
                    items.append(lead)
            else:
                items = [{"title": title, "url": url, "source": name} for title, url, _, _ in _rss(name, page)]
        except (OSError, ValueError, ElementTree.ParseError) as error:
            sources[name] = {"name": spec["name"], "status": "failed", "error": str(error), "found": 0}
            continue
        sources[name] = {"name": spec["name"], "status": "ok" if items else "empty",
                         "error": None if items else "no usable listing items found", "found": len(items)}
        if name == "profellow":
            if items:
                roundups = items
        else:
            for entry in items:
                if entry["id"] in merged:
                    _combine(merged[entry["id"]], entry)
                else:
                    merged[entry["id"]] = entry

    if official_lead is not None:
        merged[official_lead['id']] = official_lead

    for old in previous.get("leads", []):
        current = merged.get(old["id"])
        if current is None:
            merged[old["id"]] = dict(old, retained=True)
        else:
            # Keep attribution through source outages, but don't use stale hints
            # to contradict a source that has republished a new deadline.
            for key in ("sources", "source_urls"):
                current[key] = list(dict.fromkeys(old.get(key, []) + current[key]))
            current["first_seen"] = old.get("first_seen") or stamp

    counts = dict.fromkeys(("open", "forthcoming", "rolling", "closed", "retained", "conflicts"), 0)
    for lead in merged.values():
        if not lead.get("retained"):
            lead.update(retained=False, last_seen=stamp)
            lead.setdefault("first_seen", stamp)
        intake = lead.get("intake") or {}
        deadline = lead.get("deadline")
        if deadline and deadline < today.isoformat():
            availability = "closed"
        elif intake.get("rolling"):
            availability = "rolling"
        else:
            availability = "forthcoming"
        problems = list(lead.get("conflicts", []))
        if not intake and "intake is not stated on the listing" not in problems:
            problems.append("intake is not stated on the listing")
        if not deadline and not intake.get("rolling") and not any("deadline" in item for item in problems):
            problems.append("deadline is not stated or could not be parsed")
        lead.update(availability=availability, intake_label=fellowships.intake_label(intake),
                    priority=intake == window, conflicts=problems, needs_review=bool(problems))
        counts[availability] += 1
        counts["retained"] += lead["retained"]
        counts["conflicts"] += lead["needs_review"]
    leads = sorted(merged.values(), key=lambda lead: (
        not lead["priority"], lead["availability"] == "closed", not lead.get("intake"),
        lead["availability"] == "rolling", lead.get("deadline") or "9999", lead["id"],
    ))
    ok = sum(source["status"] == "ok" for source in sources.values())
    return {
        "status": "ok" if ok == len(SOURCES) else "partial" if ok else "failed",
        "generated_at": stamp, "priority_intake": window, "sources": sources,
        "counts": counts, "conflicts": [lead["id"] for lead in leads if lead["needs_review"]],
        "ready": [], "leads": leads, "roundups": roundups,
    }


def _data_dir(data_dir):
    return Path(data_dir or os.environ.get(fellowships.DATA_DIR_ENV) or fellowships.DEFAULT_DATA_DIR).expanduser()


def load_discovery(data_dir=None):
    path = _data_dir(data_dir) / DISCOVERY_FILE
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if (not isinstance(document, dict) or not isinstance(document.get("leads"), list)
            or any(not isinstance(lead, dict) or not isinstance(lead.get("id"), str)
                   for lead in document["leads"])):
        raise ValueError("expected a discovery document with identifiable leads")
    return document


def load_discovery_document(data_dir=None):
    """Read the last saved pass without a network request."""
    try:
        document = load_discovery(data_dir)
    except (OSError, ValueError) as error:
        status, message = "invalid", f"Discovery document is unreadable: {error}"
    else:
        if document is not None:
            return document
        status, message = "unconfigured", "Run fellowships_discovery.py to save a discovery pass."
    return {"status": status, "message": message, "generated_at": datetime.now(timezone.utc).isoformat(),
            "priority_intake": None, "sources": {}, "counts": None, "conflicts": [],
            "ready": [], "leads": [], "roundups": []}


def save_discovery(document, data_dir=None):
    path = _data_dir(data_dir) / DISCOVERY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    write_private_json(path, document)
    return str(path)


def write_private_json(path, document):
    """Replace one private JSON file atomically using a mode-0600 temporary file."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(document, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def main(argv=None, *, bounded_fetch=None):
    parser = argparse.ArgumentParser(description="Run one bounded weekly discovery pass.")
    parser.add_argument("--data-dir")
    parser.add_argument("--replay", help="Read captures from this directory instead of the network.")
    parser.add_argument("--dry-run", action="store_true", help="Print without writing.")
    args = parser.parse_args(argv)
    try:
        fetch = replay_fetch(args.replay) if args.replay else fetch_page
        document = discover(fetch=(lambda url: bounded_fetch(fetch, url)) if bounded_fetch else fetch,
                            previous=load_discovery(args.data_dir),
                            official_lead=_approved_openlab(args.data_dir))
        if not args.dry_run:
            save_discovery(document, args.data_dir)
    except (OSError, ValueError) as error:
        print(f"discovery: {error}", file=sys.stderr)
        return 2
    for name, entry in document["sources"].items():
        detail = entry["error"] or f"{entry['found']} items"
        print(f"discovery: {name} {entry['status']}: {detail}", file=sys.stderr)
    print(json.dumps(document, indent=2))
    return 1 if document["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
