"""Weekly discovery across the reused lead sources (ticket #8).

One bounded pass reads three configured listing pages. Leads merge by program
and intake, the next Summer intake comes first, later and rolling intakes stay
visible, and date conflicts are flagged instead of presented as ready to
apply. A repeat run never drops a tracked intake and never rewrites the
operator's shortlist source.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

import fellowships

DISCOVERY_FILE = "discovery.json"
USER_AGENT = "PiMonitor/1.0"
TIMEOUT = 20
MAX_BYTES = 2_000_000

# A lead is unverified until a targeted web read quotes its own page. The
# marking records provenance only; it never decides eligibility.
OFFICIAL = "official"
UNVERIFIED = "unverified"
TARGETED_WEB = "targeted_web"
ANSWERS_FILE = "answers.json"

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
FIELD_CLASSES = ("organisation", "term", "deadline")
AVAILABILITY = ("open", "forthcoming", "rolling", "closed")

# Only these three listing pages are ever fetched. The item class names the
# listing card on that page; a page that changes shape yields no leads for the
# source, which keeps the previous intakes instead of inventing new ones.
#
# These selectors were written against captured fixtures, not against live
# pages. Each source therefore carries adapter_verified False, and the document
# repeats that flag so no reader mistakes a synthetic selector for production
# coverage.
SOURCES = {
    "profellow": {
        "name": "ProFellow",
        "listing_url": "https://www.profellow.com/fellowships/",
        "domain": "profellow.com",
        "item_class": "fellowship",
        "adapter_verified": False,
    },
    "opportunity_desk": {
        "name": "Opportunity Desk",
        "listing_url": "https://www.opportunitydesk.org/category/fellowships/",
        "domain": "opportunitydesk.org",
        "item_class": "post",
        "adapter_verified": False,
    },
    "pathways_to_science": {
        "name": "PathwaysToScience",
        "listing_url": "https://www.pathwaystoscience.org/programs.aspx",
        "domain": "pathwaystoscience.org",
        "item_class": "program",
        "adapter_verified": False,
    },
}

SEASON_PATTERN = re.compile(
    r"\b(spring|summer|autumn|fall|winter)\s+(\d{4})\b", re.IGNORECASE
)
ROLLING_PATTERN = re.compile(r"\brolling\b", re.IGNORECASE)
DEADLINE_PATTERN = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
STATED_DEADLINE = re.compile(r"deadline", re.IGNORECASE)
YEAR_TOKEN = re.compile(r"\b(?:19|20)\d{2}\b")


def discover(fetch=None, previous=None, now=None, answers=None):
    """Run one bounded pass and return the discovery document."""
    now = now or datetime.now(timezone.utc)
    today = now.date()
    fetch = fetch or fetch_page
    window = fellowships.priority_intake(today)

    sources = {}
    collected = []
    for name, spec in SOURCES.items():
        try:
            page = fetch(spec["listing_url"])
        except (OSError, ValueError) as error:
            sources[name] = {
                "name": spec["name"],
                "adapter_verified": spec["adapter_verified"],
                "status": "failed",
                "error": str(error),
                "found": 0,
            }
            continue
        leads = leads_from_page(name, page)
        if not leads:
            sources[name] = {
                "name": spec["name"],
                "adapter_verified": spec["adapter_verified"],
                "status": "empty",
                "error": "no listing items found; the page shape may have changed",
                "found": 0,
            }
            continue
        sources[name] = {
            "name": spec["name"],
            "adapter_verified": spec["adapter_verified"],
            "status": "ok",
            "error": None,
            "found": len(leads),
        }
        collected.extend(leads)

    previous_leads = (previous or {}).get("leads") or []
    previous_by_id = {
        lead["id"]: lead
        for lead in previous_leads
        if isinstance(lead, dict) and isinstance(lead.get("id"), str)
    }
    leads = _settle(_merge(collected), previous_by_id, window, today, now)
    if answers:
        leads = [
            mark_official_evidence(lead, answers.get(lead["id"]))
            if lead["id"] in answers
            else lead
            for lead in leads
        ]

    counts = {name: 0 for name in AVAILABILITY + ("retained", "conflicts")}
    for lead in leads:
        if lead["availability"] in counts:
            counts[lead["availability"]] += 1
        if lead["retained"]:
            counts["retained"] += 1
        if lead["needs_review"]:
            counts["conflicts"] += 1

    return {
        "status": _status(sources, leads),
        "generated_at": now.isoformat(),
        "priority_intake": window,
        "sources": sources,
        "counts": counts,
        "conflicts": [lead["id"] for lead in leads if lead["needs_review"]],
        "ready": [
            lead["id"]
            for lead in leads
            if lead["availability"] in ("open", "rolling") and not lead["needs_review"]
        ],
        "leads": leads,
    }


def _status(sources, leads):
    states = [entry["status"] for entry in sources.values()]
    if all(state != "ok" for state in states):
        return "failed"
    if all(state == "ok" for state in states):
        return "ok"
    return "partial"


def fetch_page(url):
    """Fetch one configured listing page over https. No other host is allowed."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("discovery only fetches https listing pages")
    host = parts.hostname or ""
    allowed = [
        host == spec["domain"] or host.endswith("." + spec["domain"])
        for spec in SOURCES.values()
    ]
    if not any(allowed):
        raise ValueError(f"discovery does not fetch {host or 'that host'}")
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=TIMEOUT) as response:
        raw = response.read(MAX_BYTES + 1)
        charset = response.headers.get_content_charset() or "utf-8"
    if len(raw) > MAX_BYTES:
        raise ValueError("listing page is larger than the discovery limit")
    return raw.decode(charset, "replace")


def replay_fetch(directory):
    """Read one captured page per source from a directory instead of the network."""

    def fetch(url):
        for name, spec in SOURCES.items():
            if spec["listing_url"] == url:
                with open(os.path.join(directory, f"{name}.html"), encoding="utf-8") as handle:
                    return handle.read()
        raise ValueError(f"no captured page for {url}")

    return fetch


class _ListingParser(HTMLParser):
    """Collect the text, links and labelled fields of each listing card only."""

    def __init__(self, item_class):
        super().__init__(convert_charrefs=True)
        self.item_class = item_class
        self.items = []
        self._stack = []

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        record = None
        if self.item_class in classes:
            record = {"text": [], "links": [], "fields": {}}
            self.items.append(record)
        link = None
        if tag == "a" and values.get("href"):
            link = {"href": values["href"], "text": []}
        field = None
        for name in FIELD_CLASSES:
            if name in classes:
                field = {"name": name, "text": []}
        self._stack.append({"tag": tag, "record": record, "link": link, "field": field})

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index]["tag"] == tag:
                for entry in self._stack[index:]:
                    self._close(entry)
                del self._stack[index:]
                return

    def handle_data(self, data):
        for entry in self._stack:
            if entry["record"] is not None:
                entry["record"]["text"].append(data)
            if entry["link"] is not None:
                entry["link"]["text"].append(data)
            if entry["field"] is not None:
                entry["field"]["text"].append(data)

    def _close(self, entry):
        if entry["link"] is not None:
            link = {"href": entry["link"]["href"], "text": _collapse(entry["link"]["text"])}
            for open_entry in self._stack:
                if open_entry["record"] is not None:
                    open_entry["record"]["links"].append(link)
        if entry["field"] is not None:
            text = _collapse(entry["field"]["text"])
            for open_entry in self._stack:
                if open_entry["record"] is not None:
                    open_entry["record"]["fields"].setdefault(entry["field"]["name"], text)
                    break


def leads_from_page(name, page):
    """Turn one listing page into leads. Unusable cards are skipped, not guessed."""
    spec = SOURCES[name]
    parser = _ListingParser(spec["item_class"])
    parser.feed(page)
    parser.close()
    leads = []
    for item in parser.items:
        program, official_url = _program_link(spec, item)
        if not program or not official_url:
            continue
        leads.append(_lead(name, program, official_url, item))
    return leads


def _program_link(spec, item):
    for link in item["links"]:
        url = urljoin(spec["listing_url"], link["href"])
        if fellowships.url_problem(url):
            continue
        host = urlsplit(url).hostname or ""
        if host != spec["domain"] and not host.endswith("." + spec["domain"]):
            continue
        if not link["text"]:
            continue
        return link["text"], url
    return None, None


def _lead(name, program, official_url, item):
    text = _collapse(" ".join(item["text"]))
    fields = item["fields"]
    organisation = _collapse(fields.get("organisation", ""))
    intake = _intake(fields.get("term") or text)
    deadline, stated = _deadline(fields.get("deadline") or text)
    return {
        "id": _lead_id(program, intake),
        "program": program,
        "program_key": _slug(program),
        "organisation": organisation,
        "organisation_key": _slug(organisation),
        "source": name,
        "sources": [name],
        "official_url": official_url,
        "intake": intake,
        "deadline": deadline.isoformat() if deadline else None,
        "conflicts": _conflicts(intake, deadline, stated),
    }


def _merge(collected):
    merged = {}
    for lead in collected:
        key = (lead["organisation_key"], lead["program_key"], _intake_key(lead["intake"]))
        existing = merged.get(key)
        if existing is None:
            merged[key] = dict(lead)
            merged[key]["sources"] = list(lead["sources"])
            continue
        for source in lead["sources"]:
            if source not in existing["sources"]:
                existing["sources"].append(source)
        if existing["deadline"] is None and lead["deadline"] is not None:
            existing["deadline"] = lead["deadline"]
            existing["conflicts"] = lead["conflicts"]
        if not existing["organisation"] and lead["organisation"]:
            existing["organisation"] = lead["organisation"]
    return list(merged.values())


def _settle(merged, previous_by_id, window, today, now):
    stamp = now.isoformat()
    settled = []
    claimed = set()
    for lead in merged:
        entry = dict(lead)
        previous = previous_by_id.get(entry["id"])
        entry["first_seen"] = (previous or {}).get("first_seen") or stamp
        entry["last_seen"] = stamp
        entry["retained"] = False
        entry["verification"] = _carried_verification(previous)
        _derive(entry, window, today)
        claimed.add(entry["id"])
        settled.append(entry)
    for lead_id, previous in previous_by_id.items():
        if lead_id in claimed:
            continue
        kept = dict(previous)
        kept["retained"] = True
        kept.setdefault("sources", [])
        kept["verification"] = _carried_verification(previous)
        _derive(kept, window, today)
        settled.append(kept)
    settled.sort(key=_order)
    return settled


def _derive(lead, window, today):
    intake = lead.get("intake")
    lead["intake_key"] = _intake_key(intake)
    lead["intake_label"] = fellowships.intake_label(intake)
    lead["priority"] = _is_priority(intake, window)
    lead["availability"] = _availability(intake, lead.get("deadline"), window, today)
    lead["needs_review"] = bool(lead.get("conflicts"))
    return lead


def _availability(intake, deadline, window, today):
    if isinstance(intake, dict) and intake.get("rolling"):
        return "rolling"
    if not deadline:
        return "forthcoming"
    try:
        moment = date.fromisoformat(deadline)
    except (TypeError, ValueError):
        return "forthcoming"
    if moment < today:
        return "closed"
    if _is_priority(intake, window) and moment.year == window["year"]:
        return "open"
    return "forthcoming"


def _is_priority(intake, window):
    return (
        isinstance(intake, dict)
        and not intake.get("rolling")
        and intake.get("season") == window["season"]
        and intake.get("year") == window["year"]
    )


def _order(lead):
    if lead.get("priority"):
        tier = 0
    elif lead.get("availability") == "rolling":
        tier = 2
    elif lead.get("availability") == "closed":
        tier = 3
    elif lead.get("intake"):
        tier = 1
    else:
        tier = 4
    return (
        tier,
        not lead.get("deadline"),
        lead.get("deadline") or "",
        lead.get("program") or "",
    )


def _conflicts(intake, deadline, stated):
    rolling = isinstance(intake, dict) and bool(intake.get("rolling"))
    known = (
        isinstance(intake, dict)
        and intake.get("season") in fellowships.SEASON_MONTH
        and isinstance(intake.get("year"), int)
    )
    problems = []
    if not rolling and not known:
        problems.append("intake is not stated on the listing")
    if rolling:
        return problems
    if deadline is None:
        problems.append(
            "deadline is not in ISO YYYY-MM-DD form"
            if stated
            else "deadline is not stated on the listing"
        )
    elif known and deadline.year != intake["year"]:
        problems.append("deadline falls outside the stated intake window")
    return problems


def _intake(text):
    lowered = text or ""
    if ROLLING_PATTERN.search(lowered):
        return {"rolling": True}
    match = SEASON_PATTERN.search(lowered)
    if not match:
        return None
    season = match.group(1).lower()
    if season == "fall":
        season = "autumn"
    return {"season": season, "year": int(match.group(2))}


def _deadline(text):
    value = text or ""
    stated = bool(STATED_DEADLINE.search(value))
    match = DEADLINE_PATTERN.search(value)
    if not match:
        return None, stated
    try:
        return date.fromisoformat(match.group(1)), stated
    except ValueError:
        return None, stated


def _intake_key(intake):
    if not isinstance(intake, dict):
        return "unknown"
    if intake.get("rolling"):
        return "rolling"
    season = intake.get("season")
    year = intake.get("year")
    if season in fellowships.SEASON_MONTH and isinstance(year, int):
        return f"{season}-{year}"
    return "unknown"


def _lead_id(program, intake):
    return f"{_slug(program)}--{_intake_key(intake)}"


def _slug(value):
    text = YEAR_TOKEN.sub(" ", (value or "").lower())
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "unknown"


def _collapse(value):
    if isinstance(value, list):
        value = " ".join(value)
    return re.sub(r"\s+", " ", value or "").strip()


def _unverified(problem):
    return {
        "status": UNVERIFIED,
        "method": None,
        "source_url": None,
        "quote": None,
        "retrieved_at": None,
        "host": None,
        "problem": problem,
    }


def _carried_verification(previous):
    record = (previous or {}).get("verification")
    if isinstance(record, dict) and record.get("status") in (OFFICIAL, UNVERIFIED):
        return dict(record)
    return _unverified("no targeted web answer for this lead")


def mark_official_evidence(lead, answer):
    """Mark one targeted web answer as provenance for one lead.

    The answer must quote an https page on the lead's own host. Anything else
    stays unverified. This records where a claim came from; it never decides
    eligibility and never reads eligibility out of lead text.
    """
    marked = dict(lead)
    host = (urlsplit(lead.get("official_url") or "").hostname or "").lower()
    if not isinstance(answer, dict):
        marked["verification"] = _unverified("no targeted web answer for this lead")
        return marked
    if not host:
        marked["verification"] = _unverified("lead has no official URL")
        return marked
    problem = fellowships.evidence_problem(answer, host)
    if problem:
        marked["verification"] = _unverified(problem)
        return marked
    marked["verification"] = {
        "status": OFFICIAL,
        "method": TARGETED_WEB,
        "source_url": answer["source_url"],
        "quote": answer["quote"],
        "retrieved_at": answer["retrieved_at"],
        "host": host,
        "problem": None,
    }
    return marked


def load_answers(path=None, data_dir=None):
    """Read targeted web answers keyed by lead id. Nothing is guessed."""
    if path is None:
        candidate = os.path.join(_data_dir(data_dir), ANSWERS_FILE)
        if not os.path.isfile(candidate):
            return {}
        path = candidate
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    if isinstance(payload, list):
        keyed = {}
        for entry in payload:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise ValueError("every answer needs a string id")
            keyed[entry["id"]] = entry
        return keyed
    if not isinstance(payload, dict):
        raise ValueError("answers must be an object keyed by lead id")
    return payload


def _document_failure(status, message):
    return {
        "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "priority_intake": None,
        "sources": {},
        "counts": None,
        "conflicts": [],
        "ready": [],
        "leads": [],
        "message": message,
    }


def load_discovery_document(data_dir=None):
    """Read the saved discovery document for the dashboard.

    This never fetches a page. The pass runs weekly on its own; a dashboard
    request only reads what the last pass wrote, and fails closed when nothing
    is on file or the file is unreadable.
    """
    try:
        document = load_discovery(data_dir)
    except (OSError, ValueError) as error:
        return _document_failure("invalid", f"Discovery document is unreadable: {error}")
    if document is None:
        return _document_failure(
            "unconfigured",
            f"Discovery pass is not configured. Run fellowships_discovery.py to "
            f"write {DISCOVERY_FILE} in the private data directory.",
        )
    if not isinstance(document, dict) or not isinstance(document.get("leads"), list):
        return _document_failure(
            "invalid", "Discovery document is malformed: it has no lead list."
        )
    return document


def load_discovery(data_dir=None):
    """Read the previous discovery document. A corrupt file stops the run."""
    path = os.path.join(_data_dir(data_dir), DISCOVERY_FILE)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def save_discovery(document, data_dir=None):
    """Write the discovery document atomically, leaving operator state alone."""
    directory = _data_dir(data_dir)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, DISCOVERY_FILE)
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    return path


def _data_dir(data_dir=None):
    return os.path.expanduser(
        data_dir or os.environ.get(fellowships.DATA_DIR_ENV) or fellowships.DEFAULT_DATA_DIR
    )


def main(argv=None):
    """Run one discovery pass. Print exactly one JSON document on stdout."""
    parser = argparse.ArgumentParser(description="Run one bounded weekly discovery pass.")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument(
        "--replay",
        default=None,
        help="Read captured pages from this directory instead of the network.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print without writing.")
    parser.add_argument(
        "--answers",
        default=None,
        help=f"Read targeted web answers from this file, or {ANSWERS_FILE} in the data directory.",
    )
    args = parser.parse_args(argv)

    try:
        previous = load_discovery(args.data_dir)
    except ValueError as error:
        print(f"discovery: previous document is unreadable: {error}", file=sys.stderr)
        return 2

    try:
        answers = load_answers(args.answers, args.data_dir)
    except (OSError, ValueError) as error:
        print(f"discovery: answers are unreadable: {error}", file=sys.stderr)
        return 2

    fetch = replay_fetch(args.replay) if args.replay else fetch_page
    document = discover(fetch=fetch, previous=previous, answers=answers)
    for name, entry in document["sources"].items():
        detail = entry["error"] or f"{entry['found']} leads"
        print(f"discovery: {name} {entry['status']}: {detail}", file=sys.stderr)
    if answers:
        marked = [
            lead
            for lead in document["leads"]
            if (lead.get("verification") or {}).get("status") == OFFICIAL
        ]
        print(
            f"discovery: {len(marked)} official marking(s) from {len(answers)} answer(s)",
            file=sys.stderr,
        )
    if not args.dry_run:
        save_discovery(document, args.data_dir)
        print(f"discovery: wrote {DISCOVERY_FILE} to {_data_dir(args.data_dir)}", file=sys.stderr)

    json.dump(document, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 1 if document["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
