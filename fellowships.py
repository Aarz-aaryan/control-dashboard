"""Verified Fellowships shortlist (ticket #7).

One operator-captured official source runs through eligibility verification.
Eligibility is decided only by quoted HTTPS evidence on the opportunity's own
official domain. The 1-10 score is an experience-only fit and never gates the
confirmed list.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

DEFAULT_DATA_DIR = "~/fellowships"
DATA_DIR_ENV = "FELLOWSHIPS_DATA_DIR"
SOURCE_FILE = "source.json"
PROFILE_FILE = "profile.json"

OPEN = "open"
LATER = "later"
CLOSED = "closed"
UNRESOLVED = "unresolved"
INELIGIBLE = "ineligible"
BUCKETS = (OPEN, LATER, CLOSED, UNRESOLVED, INELIGIBLE)
HIDDEN_BUCKETS = (CLOSED, UNRESOLVED, INELIGIBLE)

# Ticket #8 derives the priority window from the calendar, so the weekly
# discovery pass always leads with the next Summer intake.
PRIORITY_SEASON = "summer"
SEASON_MONTH = {"spring": 3, "summer": 6, "autumn": 9, "winter": 12}
EVIDENCE_KEYS = ("source_url", "quote", "retrieved_at")


def priority_intake(today):
    """The next Summer intake: this year's until June ends, then the next year's."""
    year = today.year if today.month <= 6 else today.year + 1
    return {"season": PRIORITY_SEASON, "year": year}


def build_shortlist(source, profile, now=None):
    """Classify every record and return the confirmed shortlist envelope."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(source, dict) or not isinstance(source.get("opportunities"), list):
        raise ValueError("source must be an object with an 'opportunities' list")
    if not isinstance(profile, dict):
        raise ValueError("profile must be an object")
    experience = [item for item in (profile.get("experience") or []) if isinstance(item, str)]
    today = now.date()
    buckets = {name: [] for name in BUCKETS}
    for record in source["opportunities"]:
        bucket, entry = _classify(record, profile, experience, today)
        buckets[bucket].append(entry)
    for name in (OPEN, LATER):
        buckets[name].sort(key=_visible_sort)
    return {
        "status": "ok",
        "generated_at": now.isoformat(),
        "source": {
            "name": source.get("name") or "Official fellowship pages",
            "captured_at": source.get("captured_at"),
            "record_count": len(source["opportunities"]),
        },
        "counts": {name: len(buckets[name]) for name in BUCKETS},
        "open": buckets[OPEN],
        "later": buckets[LATER],
        "hidden": [
            {"id": entry.get("id"), "bucket": name, "reason": entry.get("reason")}
            for name in HIDDEN_BUCKETS
            for entry in buckets[name]
        ],
    }


def intake_label(intake):
    """Human label for an intake window, shared with discovery."""
    return _intake_label(intake)


def url_problem(value):
    """Why a URL is unusable, or None when it is a bare https URL."""
    return _url_problem(value)


def evidence_problem(evidence, domain):
    """Why quoted evidence is unusable for a domain, or None when it is usable."""
    return _evidence_problem(evidence, domain)


def load_shortlist(data_dir=None, now=None):
    """Read the private data directory and fail closed on anything missing."""
    directory = os.path.expanduser(data_dir or os.environ.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR)
    source_path = os.path.join(directory, SOURCE_FILE)
    profile_path = os.path.join(directory, PROFILE_FILE)
    if not os.path.isfile(source_path) or not os.path.isfile(profile_path):
        return _failed(
            "unconfigured",
            f"Fellowships source is not configured. Add {SOURCE_FILE} and {PROFILE_FILE} "
            "to the private data directory.",
        )
    try:
        source = _read_json(source_path)
        profile = _read_json(profile_path)
    except (OSError, ValueError) as error:
        return _failed("invalid", f"Fellowships source file is invalid: {error}")
    try:
        return build_shortlist(source, profile, now=now)
    except ValueError as error:
        return _failed("invalid", f"Fellowships source is invalid: {error}")


def _failed(status, message):
    return {
        "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "open": [],
        "later": [],
        "hidden": [],
        "counts": {name: 0 for name in BUCKETS},
        "message": message,
    }


def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _classify(record, profile, experience, today):
    problem = _structure_problem(record)
    if problem:
        return INELIGIBLE, {"id": _record_id(record), "reason": problem}
    if record["paid"] is not True:
        return INELIGIBLE, {"id": record["id"], "reason": "Not a paid placement."}
    if record["research"] is not True:
        return INELIGIBLE, {"id": record["id"], "reason": "Not a research placement."}
    domain = record["official_domain"].lower()
    paid_problem = _evidence_problem(record.get("paid_evidence"), domain)
    if paid_problem:
        return UNRESOLVED, {"id": record["id"], "reason": f"Paid status not verified: {paid_problem}."}
    eligibility = []
    unresolved = None
    for requirement in record.get("requirements") or []:
        verdict, line = _check_requirement(requirement, profile, domain)
        if verdict == INELIGIBLE:
            return INELIGIBLE, {"id": record["id"], "reason": f"Fails requirement: {line['label']}."}
        if verdict == UNRESOLVED and unresolved is None:
            unresolved = f"Requirement not verified: {line['label']}."
        eligibility.append(line)
    if unresolved:
        return UNRESOLVED, {"id": record["id"], "reason": unresolved}
    deadline = _deadline(record)
    if deadline is not None and deadline < today:
        return CLOSED, {"id": record["id"], "reason": f"Round closed on {deadline.isoformat()}."}
    intake = record.get("intake")
    signals = [item for item in (record.get("experience_signals") or []) if isinstance(item, str)]
    score, explanation = _score(signals, experience)
    bucket = OPEN if _is_priority(intake, today) else LATER
    return bucket, {
        "id": record["id"],
        "title": record["title"],
        "organisation": record["organisation"],
        "official_url": record["official_url"],
        "application_url": record["application_url"],
        "intake": _intake_label(intake),
        "deadline": deadline.isoformat() if deadline else None,
        "bucket": bucket,
        "score": score,
        "score_explanation": explanation,
        "eligibility": eligibility,
        "paid_evidence": _evidence_fields(record.get("paid_evidence")),
    }


def _structure_problem(record):
    if not isinstance(record, dict):
        return "Record is not an object."
    for key in ("id", "title", "organisation", "official_domain"):
        value = record.get(key)
        if not isinstance(value, str) or not value.strip():
            return f"Missing {key}."
    for key in ("official_url", "application_url"):
        problem = _url_problem(record.get(key))
        if problem:
            return f"{key} {problem}."
    if not isinstance(record.get("paid"), bool) or not isinstance(record.get("research"), bool):
        return "paid and research must be booleans."
    if record.get("deadline") is not None and not _is_iso_date(record.get("deadline")):
        return "deadline must be an ISO date or null."
    return None


def _check_requirement(requirement, profile, domain):
    if not isinstance(requirement, dict) or not isinstance(requirement.get("label"), str):
        return UNRESOLVED, {"label": "Unnamed requirement", "evidence": {}}
    line = {"label": requirement["label"], "evidence": _evidence_fields(requirement.get("evidence"))}
    if _evidence_problem(requirement.get("evidence"), domain):
        return UNRESOLVED, line
    actual = profile.get(requirement.get("field"))
    if actual is None:
        return UNRESOLVED, line
    check = requirement.get("check")
    if check == "in":
        values = requirement.get("values")
        if not isinstance(values, list) or not values:
            return UNRESOLVED, line
        return (None if actual in values else INELIGIBLE), line
    if check == "max":
        limit = requirement.get("value")
        if not isinstance(limit, int) or isinstance(limit, bool):
            return UNRESOLVED, line
        return (None if actual <= limit else INELIGIBLE), line
    return UNRESOLVED, line


def _evidence_problem(evidence, domain):
    if not isinstance(evidence, dict):
        return "no quoted official evidence"
    problem = _url_problem(evidence.get("source_url"))
    if problem:
        return f"evidence {problem}"
    host = (urlsplit(evidence["source_url"]).hostname or "").lower()
    if host != domain and not host.endswith("." + domain):
        return "evidence is not on the official domain"
    if not isinstance(evidence.get("quote"), str) or not evidence["quote"].strip():
        return "evidence has no quote"
    if not isinstance(evidence.get("retrieved_at"), str) or not evidence["retrieved_at"].strip():
        return "evidence has no retrieval date"
    return None


def _evidence_fields(evidence):
    if not isinstance(evidence, dict):
        return {}
    return {key: evidence[key] for key in EVIDENCE_KEYS if isinstance(evidence.get(key), str)}


def _url_problem(value):
    if not isinstance(value, str) or not value.strip():
        return "is missing"
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc:
        return "must be an https URL"
    return None


def _is_iso_date(value):
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


def _deadline(record):
    value = record.get("deadline")
    return date.fromisoformat(value) if value else None


def _record_id(record):
    value = record.get("id") if isinstance(record, dict) else None
    return value if isinstance(value, str) and value.strip() else "unknown"


def _intake_label(intake):
    if not isinstance(intake, dict):
        return "Unknown intake"
    if intake.get("rolling"):
        return "Rolling"
    season = intake.get("season")
    year = intake.get("year")
    if season in SEASON_MONTH and isinstance(year, int):
        return f"{season.title()} {year}"
    return "Unknown intake"


def _is_priority(intake, today):
    window = priority_intake(today)
    return (
        isinstance(intake, dict)
        and intake.get("season") == window["season"]
        and intake.get("year") == window["year"]
    )


def _score(signals, experience):
    if not signals:
        return 1, "No experience signals are listed for this opportunity."
    matched = [signal for signal in signals if signal in experience]
    missing = [signal for signal in signals if signal not in experience]
    score = 1 + (9 * len(matched)) // len(signals)
    explanation = (
        f"Matched {len(matched)} of {len(signals)} experience signals: "
        + (", ".join(matched) if matched else "none")
    )
    if missing:
        explanation += ". Missing: " + ", ".join(missing)
    return score, explanation + "."


def _visible_sort(item):
    deadline = item["deadline"]
    return (deadline is None, deadline or "", -item["score"])
