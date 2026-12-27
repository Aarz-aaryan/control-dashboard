"""Verified Fellowships shortlist from operator and reviewed intake records."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_DATA_DIR = "~/fellowships"
DATA_DIR_ENV = "FELLOWSHIPS_DATA_DIR"
SOURCE_FILE = "source.json"
PROFILE_FILE = "profile.json"
REVIEWED_FILE = "reviewed.json"
GENERATED_FILE = "generated-evidence.json"
OPENLAB_ID = "cern-openlab--summer-2027"
REVIEW_MAX_AGE = timedelta(days=30)
APPLICATION_WINDOWS = ("open", "rolling", "forthcoming", "closed")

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


def build_shortlist(source, profile, now=None, reviewed=()):
    """Classify every record and return the confirmed shortlist envelope."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(source, dict) or not isinstance(source.get("opportunities"), list):
        raise ValueError("source must be an object with an 'opportunities' list")
    if not isinstance(profile, dict):
        raise ValueError("profile must be an object")
    experience = _string_items(profile.get("experience"))
    buckets = {name: [] for name in BUCKETS}
    records = source["opportunities"]
    ids = {_record_id(record) for record in records}
    rounds = {_round_key(record) for record in records} - {None}
    latest_review = None
    for record in records:
        bucket, entry = _classify(record, profile, experience, now, is_review=False)
        buckets[bucket].append(entry)
    for record in reviewed:
        round_key = _round_key(record)
        if _record_id(record) in ids or (round_key is not None and round_key in rounds):
            continue
        ids.add(_record_id(record))
        if round_key is not None:
            rounds.add(round_key)
        stamp = _review_stamp(record, now)
        if stamp is not None and (latest_review is None or stamp > latest_review):
            latest_review = stamp
        bucket, entry = _classify(record, profile, experience, now, is_review=True)
        buckets[bucket].append(entry)
    for name in (OPEN, LATER):
        buckets[name].sort(key=_visible_sort)
    return {
        "status": "ok",
        "generated_at": now.isoformat(),
        "source": {
            "name": source.get("name") or "Official fellowship pages",
            "captured_at": source.get("captured_at"),
            "record_count": sum(map(len, buckets.values())),
            "reviewed_at": latest_review.isoformat() if latest_review else None,
        },
        "counts": {name: len(buckets[name]) for name in BUCKETS},
        "open": buckets[OPEN],
        "later": buckets[LATER],
        "closed": buckets[CLOSED],
        "hidden": [
            {"id": entry.get("id"), "bucket": name, "reason": entry.get("reason")}
            for name in HIDDEN_BUCKETS
            for entry in buckets[name]
        ],
    }


def intake_label(intake):
    """Human label for an intake window, shared with discovery."""
    return _intake_label(intake)


def load_shortlist(data_dir=None, now=None):
    """Read the private data directory and fail closed on anything missing."""
    directory = os.path.expanduser(data_dir or os.environ.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR)
    source_path = os.path.join(directory, SOURCE_FILE)
    profile_path = os.path.join(directory, PROFILE_FILE)
    reviewed_path = os.path.join(directory, REVIEWED_FILE)
    has_source = os.path.isfile(source_path)
    generated_path = os.path.join(directory, GENERATED_FILE)
    if not os.path.isfile(profile_path) or not any(map(os.path.isfile, (source_path, reviewed_path, generated_path))):
        return _failed(
            "unconfigured",
            f"Add {PROFILE_FILE} and an intake file ({SOURCE_FILE}, {REVIEWED_FILE}, or {GENERATED_FILE}).",
        )
    reviewed = []
    review_error = None
    try:
        review_source = _read_json(reviewed_path)
        if not isinstance(review_source, dict) or not isinstance(review_source.get("opportunities"), list):
            raise ValueError("expected an opportunities list")
        reviewed = review_source["opportunities"]
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError) as error:
        if not has_source:
            return _failed("invalid", f"Reviewed intake file is invalid: {error}")
        review_error = "Reviewed intake file is unreadable. Showing operator records only."
    try:
        source = _read_json(source_path) if has_source else {"opportunities": []}
        profile = _read_json(profile_path)
        generated_error = False
        progress = None
        if not review_error:
            try:
                generated = _read_json(generated_path)
                if not isinstance(generated, dict) or not isinstance(generated.get("opportunities"), list):
                    raise ValueError("expected an opportunities list")
                reviewed = [*reviewed, *generated["opportunities"]]
                progress = _verification_progress(generated)
            except FileNotFoundError:
                pass
            except (OSError, ValueError, RecursionError):
                generated_error = True
        result = build_shortlist(source, profile, now=now, reviewed=reviewed)
        if progress is not None:
            result["verification_progress"] = progress
        if generated_error:
            result["generated_intake_error"] = "Generated evidence is unreadable. Showing operator records only."
        if review_error:
            result["reviewed_intake_error"] = review_error
        return result
    except (OSError, ValueError) as error:
        return _failed("invalid", f"Fellowships source is invalid: {error}")


def _verification_progress(generated):
    stamp, outcomes = generated.get('generated_at'), generated.get('outcomes')
    if not isinstance(outcomes, list):
        return None
    public = []
    for outcome in outcomes:
        if (not isinstance(outcome, dict) or outcome.get('status') not in ('confirmed', 'draft', 'held', 'deferred')
                or not all(isinstance(outcome.get(key), str) for key in ('id', 'reason'))):
            continue
        row = {key: outcome[key] for key in ('id', 'status', 'reason')}
        if isinstance(outcome.get('checked_at'), str):
            row['checked_at'] = outcome['checked_at']
        if outcome.get('retained') is True:
            row['retained'] = True
        public.append(row)
    return {'generated_at': stamp if isinstance(stamp, str) else None, 'outcomes': public}


def _failed(status, message):
    return {
        "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "open": [],
        "later": [],
        "closed": [],
        "hidden": [],
        "counts": {name: 0 for name in BUCKETS},
        "message": message,
    }


def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _round_key(record):
    if not isinstance(record, dict) or _url_problem(record.get("official_url")):
        return None
    intake = _intake_label(record.get("intake"))
    if intake == "Unknown intake":
        return None
    url = urlsplit(record["official_url"])
    return url.netloc.lower(), url.path.rstrip("/"), url.query, intake


def _review_stamp(record, now, *, allow_stale=False):
    try:
        stamp = datetime.fromisoformat(record["reviewed_at"])
        if (stamp.tzinfo is not None and stamp <= now + timedelta(hours=1)
                and (allow_stale or stamp >= now - REVIEW_MAX_AGE)):
            return stamp
    except (TypeError, ValueError, KeyError):
        pass
    return None


def _review_problem(record, domain, now, *, closed):
    if not _review_stamp(record, now, allow_stale=closed):
        return "Review date is stale, missing, or invalid."
    links = record.get("lead_urls")
    if not isinstance(links, list) or not links or any(_url_problem(url) for url in links):
        return "Review is missing discovery links."
    if not _domain_matches(urlsplit(record["official_url"]).hostname, domain):
        return "Program URL is not on the official domain."
    if _intake_label(record.get("intake")) == "Unknown intake":
        return "Intake is not verified."
    if record.get("application_window") not in APPLICATION_WINDOWS:
        return "Application window is not verified."
    if not isinstance(record.get("requirements"), list) or not record["requirements"]:
        return "Eligibility requirements are not verified."
    return None


def application_window_at(record, now):
    """Return the effective window and exact cutoff for a saved record."""
    deadline = _deadline(record)
    deadline_timezone = record.get("deadline_timezone")
    try:
        tz = ZoneInfo(deadline_timezone) if deadline_timezone else timezone.utc
    except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Invalid deadline timezone.") from exc
    window = record.get("application_window") or "unknown"
    cutoff = record.get('deadline_at')
    if cutoff is not None:
        try:
            cutoff = datetime.fromisoformat(cutoff)
            if cutoff.tzinfo is None or cutoff.astimezone(tz).date() != deadline:
                raise ValueError('cutoff must be a timestamp on the local deadline date')
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid deadline timestamp.") from exc
    if (cutoff is not None and now >= cutoff) or (deadline is not None and deadline < now.astimezone(tz).date()):
        window = "closed"
    return window, cutoff


def _classify(record, profile, experience, now, is_review):
    problem = _structure_problem(record)
    if problem:
        return INELIGIBLE, {"id": _record_id(record), "reason": problem}
    if record["paid"] is not True:
        return INELIGIBLE, {"id": record["id"], "reason": "Not a paid placement."}
    if record["research"] is not True:
        return INELIGIBLE, {"id": record["id"], "reason": "Not a research placement."}
    try:
        window, cutoff = application_window_at(record, now)
    except ValueError as exc:
        return UNRESOLVED, {"id": record["id"], "reason": str(exc)}
    deadline = _deadline(record)
    domain = record["official_domain"].lower()
    if is_review and (problem := _review_problem(record, domain, now, closed=window == "closed")):
        return UNRESOLVED, {"id": record["id"], "reason": problem}
    paid_problem = _evidence_problem(record.get("paid_evidence"), domain)
    if paid_problem:
        return UNRESOLVED, {"id": record["id"], "reason": f"Paid status not verified: {paid_problem}."}
    eligibility = []
    unresolved = None
    requirements = record.get("requirements") or []
    if not isinstance(requirements, list):
        return UNRESOLVED, {"id": record["id"], "reason": "Invalid eligibility requirements."}
    if record["id"] == OPENLAB_ID and not any(
        isinstance(rule, dict) and rule.get("field") == "phd_candidate"
        and rule.get("check") == "is" and rule.get("value") is False
        for rule in requirements
    ):
        return UNRESOLVED, {"id": record["id"], "reason": "Refresh CERN evidence for the PhD candidacy rule."}
    for requirement in requirements:
        verdict, line = _check_requirement(requirement, profile, domain, is_review)
        if verdict == INELIGIBLE:
            return INELIGIBLE, {"id": record["id"], "reason": f"Fails requirement: {line['label']}."}
        if verdict == UNRESOLVED and unresolved is None:
            unresolved = f"Requirement not verified: {line['label']}."
        eligibility.append(line)
    if unresolved:
        return UNRESOLVED, {"id": record["id"], "reason": unresolved}
    intake = record.get("intake")
    date_conflict = record.get("date_conflict")
    conflicts = profile.get("confirmed_date_conflicts")
    if isinstance(conflicts, dict) and conflicts.get(record["id"]) is True:
        date_conflict = "Confirmed applicant schedule conflict."
    schedule = record.get("placement_schedule")
    if (isinstance(schedule, dict) and _is_iso_date(schedule.get("ideal_start_date"))
            and type(schedule.get("duration_months")) is int and schedule["duration_months"] > 0
            and not any(_evidence_problem(schedule.get(key), domain)
                        for key in ("ideal_start_evidence", "duration_evidence"))):
        schedule = {
            "ideal_start_date": schedule["ideal_start_date"],
            "duration_months": schedule["duration_months"],
            "ideal_start_evidence": _evidence_fields(schedule["ideal_start_evidence"]),
            "duration_evidence": _evidence_fields(schedule["duration_evidence"]),
        }
    else:
        schedule = None
    signals = _string_items(record.get("experience_signals"))
    score, explanation = _score(signals, experience)
    bucket = CLOSED if window == "closed" else (OPEN if _is_priority(intake, now.date()) else LATER)
    subject = record.get("mail_history_subject")
    return bucket, {
        "mail_history_subject": subject.strip() if isinstance(subject, str) else "",
        "id": record["id"],
        "title": record["title"],
        "organisation": record["organisation"],
        "official_url": record["official_url"],
        "application_url": record["application_url"],
        "intake": _intake_label(intake),
        "deadline": deadline.isoformat() if deadline else None,
        "deadline_timezone": record.get("deadline_timezone"),
        **({"deadline_at": cutoff.isoformat()} if cutoff is not None else {}),
        "start_date": record.get("start_date"),
        "end_date": record.get("end_date"),
        **({"placement_schedule": schedule} if schedule else {}),
        "date_conflict": date_conflict,
        "application_window": window,
        "ready_to_apply": window in ("open", "rolling") and not date_conflict,
        "lead_urls": record["lead_urls"] if is_review else [],
        "reviewed_at": record["reviewed_at"] if is_review else None,
        "bucket": bucket,
        **({"reason": "Application window is closed."} if bucket == CLOSED else {}),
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
    for key in ("deadline", "start_date", "end_date"):
        if record.get(key) is not None and not _is_iso_date(record[key]):
            return f"{key} must be an ISO date or null."
    if record.get("start_date") and record.get("end_date") and record["start_date"] > record["end_date"]:
        return "End date is before start date."
    if record.get("date_conflict") is not None and not isinstance(record["date_conflict"], str):
        return "date_conflict must be text or null."
    return None


def _graduation_year(value):
    return type(value) is int and 2000 <= value <= 2099


def _check_requirement(requirement, profile, domain, is_review):
    if not isinstance(requirement, dict) or not isinstance(requirement.get("label"), str):
        return UNRESOLVED, {"label": "Unnamed requirement", "evidence": {}}
    line = {"label": requirement["label"], "evidence": _evidence_fields(requirement.get("evidence"))}
    if _evidence_problem(requirement.get("evidence"), domain, allow_fallback=is_review):
        return UNRESOLVED, line
    field = requirement.get("field")
    check = requirement.get("check")
    if check == "unrestricted" and field is None:
        return None, line
    actual = profile.get(field) if isinstance(field, str) else None
    if actual is None:
        return UNRESOLVED, line
    if field == "graduation_year":
        expected = requirement.get("values") if check == "in" else [requirement.get("value")]
        if not (_graduation_year(actual) and isinstance(expected, list) and expected
                and all(_graduation_year(value) for value in expected)):
            return UNRESOLVED, line
    if check == "is":
        expected = requirement.get("value")
        if type(actual) is not bool or type(expected) is not bool:
            return UNRESOLVED, line
        return (None if actual is expected else INELIGIBLE), line
    if check == "min":
        limit = requirement.get("value")
        if type(limit) is not int or type(actual) is not int or actual < 0:
            return UNRESOLVED, line
        return (None if actual >= limit else INELIGIBLE), line
    if check == "in":
        values = requirement.get("values")
        if not isinstance(values, list) or not values:
            return UNRESOLVED, line
        return (None if actual in values else INELIGIBLE), line
    if check == "max":
        limit = requirement.get("value")
        if type(limit) is not int or type(actual) is not int:
            return UNRESOLVED, line
        return (None if actual <= limit else INELIGIBLE), line
    return UNRESOLVED, line


def _domain_matches(host, domain):
    return bool(host and (host == domain or host.endswith("." + domain)))


def _evidence_problem(evidence, domain, allow_fallback=False):
    if not isinstance(evidence, dict):
        return "no quoted official evidence"
    problem = _url_problem(evidence.get("source_url"))
    if problem:
        return f"evidence {problem}"
    host = (urlsplit(evidence["source_url"]).hostname or "").lower()
    if not _domain_matches(host, domain) and not (allow_fallback and evidence.get("method") == "targeted_web"):
        return "evidence is not on the official domain"
    if not isinstance(evidence.get("quote"), str) or not evidence["quote"].strip():
        return "evidence has no quote"
    if not isinstance(evidence.get("retrieved_at"), str) or not evidence["retrieved_at"].strip():
        return "evidence has no retrieval date"
    return None


def _evidence_fields(evidence):
    if not isinstance(evidence, dict):
        return {}
    return {key: evidence[key] for key in (*EVIDENCE_KEYS, "method") if isinstance(evidence.get(key), str)}


def _url_problem(value):
    if not isinstance(value, str) or not value.strip():
        return "is missing"
    try:
        parts = urlsplit(value)
        if parts.scheme == "https" and parts.hostname and parts.username is None and parts.password is None:
            return None
    except ValueError:
        pass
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
    if isinstance(season, str) and season in SEASON_MONTH and type(year) is int:
        return f"{season.title()} {year}"
    return "Unknown intake"


def _is_priority(intake, today):
    window = priority_intake(today)
    return (
        isinstance(intake, dict)
        and intake.get("season") == window["season"]
        and intake.get("year") == window["year"]
    )


def _string_items(items):
    return [item for item in items if isinstance(item, str)] if isinstance(items, list) else []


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
