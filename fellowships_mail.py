"""Email receipts for Fellowships applications (ticket #10).

The tab keeps operator status apart from discovery data (ticket #9). This module
adds the inbox half. A read-only mailbox adapter is injected by the caller, only
messages that arrive after the last check are read, and only a message from the
opportunity's own mail domain changes a status.

A receipt records that the application was sent. A clear, uniquely matched reply
also records that someone answered, and names the outcome only when the message
states exactly one of the supported ones. A receipt never moves a reply back.

Nothing here sends, moves, labels or deletes mail. The adapter is only ever asked
for messages, so a poll cannot change a mailbox. HTTPS links alone reach the tab;
the display layer drops any other scheme.
"""
import fcntl
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit

import fellowships
import fellowships_classify
import fellowships_nextcloud
import fellowships_review
import fellowships_status

CHECKPOINT_FILE = "mail.json"

RECEIPT_PHRASES = (
    "application received",
    "application has been received",
    "application was received",
    "application submitted",
    "application has been submitted",
    "we have received your application",
    "we received your application",
    "thank you for applying",
    "thanks for applying",
)

# A reply states a decision to the applicant, so each pattern puts the decision
# next to the applicant. A bare decision word is not enough: a careers
# newsletter can offer an "interview skills workshop", and a receipt can
# describe a future step ("shortlisted candidates will be invited to an
# interview") without deciding anything.
REPLY_LABELS = (
    ("interview", (
        r"\binvit\w*\s+(?:you|your)\b[^.;!?]{0,80}?\binterview\b",
        r"\binvitation\s+to\s+(?:an?\s+)?interview\b",
        r"\byour\s+interview\s+(?:is|has\s+been|will\s+be)\s+"
        r"(?:on|scheduled|arranged|confirmed|held)\b",
    )),
    ("action_needed", (
        r"\bplease\s+(?:provide|submit|send|complete|upload|supply|confirm)\b",
        r"\baction\s+(?:is\s+)?required\b",
        r"\b(?:further|additional)\s+(?:information|details|documents?|evidence)\s+"
        r"(?:is|are)\s+(?:required|needed)\b",
        r"\byou\s+must\s+(?:provide|submit|send|upload)\b",
    )),
    ("offer", (
        r"\boffer\s+you\s+(?:a|an|the)\b",
        r"\boffer\s+of\s+(?:a|an|admission)\b",
        r"\bwe\s+are\s+(?:pleased|delighted|happy|glad)\s+to\s+offer\b",
        r"\byour\s+application\s+(?:has\s+been|was)\s+successful\b",
    )),
    ("rejection", (
        r"\bwe\s+regret\b",
        r"\bunsuccessful\b",
        r"\bnot\s+(?:been\s+)?(?:selected|short-?listed)\b",
        r"\byour\s+application\s+(?:has\s+been|was)\s+(?:rejected|declined)\b",
        r"\bwe\s+(?:cannot|are\s+unable\s+to)\s+offer\s+you\b",
    )),
)

# Decisions the tab shows without naming an outcome, again next to the applicant.
DECISION_PATTERNS = (
    r"\b(?:on|placed\s+on|added\s+to|put\s+on)\s+(?:the\s+)?wait(?:ing)?\s*-?\s*list\b",
    r"\byou\s+(?:have\s+been|were|are)\s+short-?listed\b",
    r"\byour\s+application\s+(?:has\s+been|was|is)\s+short-?listed\b",
    r"\bwe\s+(?:have\s+)?short-?list\s+you\b",
)

_SENTENCE = re.compile(r"[.;!?\n]+")
_CONDITIONAL = re.compile(
    r"\bif\b|\bunless\b|\bwhether\b|\bonce\b|\bshould\s+you\b"
    r"|\bin\s+the\s+event\b"
    r"|\b(?:short-?listed|successful|eligible|unsuccessful)\s+"
    r"(?:candidates|applicants|students)\b"
)

# General calls for applications are not updates about an existing application.
_APPLICATION = (
    r"\b(?:your|my)\s+(?:(?:fellowship|studentship|internship|research)\s+)?application\b",
    r"\bapplication\s+(?:status|update|decision|reference|id|number)\b",
)
_APPLICATION_INVITE = re.compile(
    r"\b(?:start|submit|send|prepare|begin)\s+(?:your|an?)\s+application\b")

_DOMAIN = re.compile(r"[a-z0-9.-]+$")

def checkpoint_path(data_dir=None):
    directory = os.path.expanduser(
        data_dir or os.environ.get(fellowships.DATA_DIR_ENV) or fellowships.DEFAULT_DATA_DIR)
    return os.path.join(directory, CHECKPOINT_FILE)


@contextmanager
def intake_lock(data_dir=None):
    """Serialize dashboard mail/status writes with the scheduled poll process."""
    path = checkpoint_path(data_dir) + '.lock'
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'a', encoding='utf-8') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def load_checkpoint(data_dir=None):
    """Return {cursor, messages}. A missing file means nothing was read yet."""
    path = checkpoint_path(data_dir)
    if not os.path.isfile(path):
        return {"cursor": None, "messages": {}}
    with open(path, encoding="utf-8") as handle:
        return _checkpoint(json.load(handle))


def seed_checkpoint(cursor, message_id=None, data_dir=None, *, known_ids=()):
    """Start the checkpoint at one known point so the first run reads only new mail.

    Known IDs in the anchor second are recorded as skipped. They must not move
    a status during polling. An empty label has no anchor
    message, so it records the start watermark alone: the cursor is then a whole
    UTC second, and an arrival in that same second still comes back next time.
    Later runs read from the cursor on. An existing cursor is never overwritten.
    """
    if not isinstance(cursor, str) or not cursor.strip():
        raise ValueError("a checkpoint cursor must be a timestamp")
    anchors = tuple(known_ids) + (() if message_id is None else (message_id,))
    if any(not isinstance(identifier, str) or not identifier.strip() for identifier in anchors):
        raise ValueError("a checkpoint must name its anchor message")
    with intake_lock(data_dir):
        current = load_checkpoint(data_dir)
        if current["cursor"] is not None:
            return current
        messages = current["messages"]
        for identifier in anchors:
            messages.setdefault(identifier, {"received_at": cursor, "outcome": "skipped"})
        seeded = {"cursor": cursor, "messages": messages}
        _write(checkpoint_path(data_dir), seeded)
        return seeded


def run_intake(adapter, data_dir=None, now=None, classifier=None):
    """Read new messages once and apply the explicit receipts among them.

    Returns a report of what happened to each message, so an operator can see
    why a status did not change. A malformed checkpoint raises instead of being
    overwritten. An unclear message is held for review instead of changing a
    status. The injected classifier suggests a label only when application mail
    has no clear local outcome. It receives only the redacted subject and body.
    """
    moment = now or datetime.now(timezone.utc)
    with intake_lock(data_dir):
        checkpoint = load_checkpoint(data_dir)
        messages = adapter.fetch_messages(since=checkpoint["cursor"])
        return _process(messages, checkpoint, moment, data_dir, classifier)


def run_history(adapter, opportunity, subject, data_dir=None, classifier=None):
    """Process one subject search without seeding or advancing the poll cursor."""
    messages = adapter.find_past_messages(subject)
    with intake_lock(data_dir):
        return _process(messages, load_checkpoint(data_dir), datetime.now(timezone.utc),
                        data_dir, classifier, scope=opportunity)


def _process(messages, checkpoint, moment, data_dir, classifier, scope=None):
    items = _visible_items(moment, data_dir)
    results = []
    duplicates = 0
    cursor = checkpoint["cursor"]
    seen = checkpoint["messages"]
    changed = False
    for message in _ordered(messages):
        identifier = message["id"]
        received_at = message["received_at"]
        if scope is None:
            cursor = received_at if cursor is None else max(cursor, received_at)
        # The bootstrap anchor was not processed. Only an explicit search can recover it.
        if identifier in seen and (scope is None or seen[identifier]["outcome"] != "skipped"):
            duplicates += 1
            continue
        result = _handle(message, items, moment, data_dir, classifier, scope)
        results.append(result)
        if scope is None or scope in result["opportunities"]:
            seen[identifier] = {"received_at": received_at, "outcome": result["outcome"]}
            changed = True
    if changed or cursor != checkpoint["cursor"]:
        _write(checkpoint_path(data_dir), {"cursor": cursor, "messages": seen})
    report = {"checked_at": moment.isoformat(), "results": results}
    if scope is not None:
        report["duplicates"] = duplicates
    return report


def _handle(message, items, moment, data_dir, classifier=None, scope=None):
    identifier = message["id"]
    statements = _statements(message)
    relevant = _stated(_APPLICATION, [_APPLICATION_INVITE.sub("", text) for text in statements])
    named = [label for label in _named(statements) if label != "action_needed" or relevant]
    outcome = named[0] if len(named) == 1 else None
    reply = bool(named) or _stated(DECISION_PATTERNS, statements)
    receipt = _is_receipt(message)
    if not (reply or receipt or relevant):
        return {"message_id": identifier, "outcome": "ignored", "opportunities": []}
    sender = _sender_domain(message.get("sender"))
    plausible = _candidates(items, sender)
    candidates = [item["id"] for item in plausible]
    if not candidates or (scope is not None and scope not in candidates):
        return {"message_id": identifier, "outcome": "unmatched", "opportunities": []}
    kind = fellowships_review.UNCLEAR
    if reply:
        kind = fellowships_review.REPLY
    elif receipt:
        kind = fellowships_review.RECEIPT
    match = _explicit_intake(message, statements, plausible, sender)
    if match is None or (scope is not None and scope != match) or kind == fellowships_review.UNCLEAR:
        suggestion = fellowships_classify.suggest(
            message, unclear=kind == fellowships_review.UNCLEAR, local=outcome,
            classifier=classifier)
        fellowships_review.hold(message, candidates, kind, suggestion=suggestion, data_dir=data_dir)
        return {"message_id": identifier, "outcome": "ambiguous", "opportunities": candidates}
    opportunity = match
    status = fellowships_status.HEARD_BACK if reply else fellowships_status.APPLIED
    changed = fellowships_status.apply_mail(
        opportunity, status, _receipt(message), data_dir=data_dir, now=moment, outcome=outcome)
    result = ("replied" if reply else "applied") if changed else "preserved"
    return {"message_id": identifier, "outcome": result, "opportunities": [opportunity]}


def _visible_items(now, data_dir):
    """Return current and tracked closed entries used for sender matching."""
    shortlist = fellowships.load_shortlist(now=now, data_dir=data_dir)
    closed = list(shortlist['closed'])
    payload = fellowships_status.attach_status(shortlist, data_dir)
    config = os.environ.get('FELLOWSHIPS_NEXTCLOUD_CONFIG')
    known_closed = {item['id'] for item in payload['closed']}
    if config and any(item['id'] not in known_closed for item in closed):
        _, _, rows = fellowships_nextcloud.Table(config).rows()
        for item in closed:
            if item['id'] in known_closed:
                continue
            _, cells = rows.get(item['id'], (None, {}))
            state = str(cells.get(fellowships_nextcloud.MANUAL) or '').strip().lower()
            if state in ('applied', 'heard back'):
                payload['closed'].append(item)
    return payload["open"] + payload["later"] + payload["closed"]


def _candidates(items, sender_domain):
    """Return plausible intakes without settling attribution by host."""
    if not sender_domain:
        return []
    return [item for item in items if (host := _host(item.get("official_url")))
            and (host == sender_domain or host.endswith("." + sender_domain)
                 or sender_domain.endswith("." + host))]


def _contains(text, phrase):
    if not phrase:
        return False
    return bool(re.search(r"(?<!\w)" + re.escape(phrase.casefold()) + r"(?!\w)", text.casefold()))


def _explicit_intake(message, statements, candidates, sender):
    """Require an intake subject or a stated title and round, not just a host."""
    matches = []
    for item in candidates:
        title, intake = item["title"], item["intake"]
        round_words = intake.split()
        has_round = len(round_words) == 2 and round_words[1].isdigit()
        subject_match = _contains(message.get("subject") or "", item["mail_history_subject"])
        title_match = has_round and any(
            _contains(line, title) and all(_contains(line, word) for word in round_words)
            for line in statements)
        if subject_match or title_match:
            matches.append(item)
    if len(matches) != 1:
        return None
    match, = matches
    host = _host(match["official_url"])
    if len(candidates) > 1 and host.endswith("." + sender):
        return None  # Shared parent relay.
    if any(item is not match and item["intake"] == match["intake"]
           and _host(item["official_url"]) == host for item in candidates):
        return None  # A title or subtitle cannot settle overlapping rounds on one host.
    return match["id"]


def _sender_domain(sender):
    """Return the bare domain of a sender, named or as a plain address.

    A mailbox adapter may hand back the header as displayed, such as
    "Fellowships Office <fellowships@research.example.org>".
    """
    if not isinstance(sender, str):
        return None
    address = sender.strip()
    if "<" in address and ">" in address:
        address = address[address.index("<") + 1:address.index(">")]
    address = address.rsplit("@", 1)[-1].strip().lower()
    match = _DOMAIN.search(address)
    return match.group(0).strip(".") if match else None


def _host(url):
    if not isinstance(url, str) or not url:
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _text(message):
    return ((message.get("subject") or "") + "\n" + (message.get("body") or "")).lower()


def _statements(message):
    """Return the readable part of each sentence.

    A condition ("if your application is shortlisted") and a class of
    candidates ("shortlisted candidates") describe a future process, not a
    decision to the applicant, so the words after them do not count.
    """
    statements = []
    for sentence in _SENTENCE.split(_text(message)):
        condition = _CONDITIONAL.search(sentence)
        statements.append(sentence[:condition.start()] if condition else sentence)
    return statements


def _stated(patterns, statements):
    return any(re.search(pattern, statement)
               for pattern in patterns
               for statement in statements)


def _named(statements):
    """Return the supported outcome labels the statements name, in tab order."""
    return [label for label, patterns in REPLY_LABELS
            if _stated(patterns, statements)]


def _is_receipt(message):
    text = _text(message)
    return any(phrase in text for phrase in RECEIPT_PHRASES)


def _receipt(message):
    link = message.get("link")
    return {
        "message_id": message["id"],
        "link": link if isinstance(link, str) and link else None,
        "received_at": message["received_at"],
    }


def _ordered(messages):
    """Return the messages oldest first, so the newest receipt for an entry wins."""
    rows = []
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("message must be an object")
        identifier = message.get("id")
        received_at = message.get("received_at")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("message must carry an id")
        if not isinstance(received_at, str) or not received_at.strip():
            raise ValueError("message " + identifier + " must carry received_at")
        rows.append(message)
    return sorted(rows, key=lambda message: (message["received_at"], message["id"]))


def _checkpoint(document):
    if not isinstance(document, dict):
        raise ValueError("mail checkpoint must be an object")
    cursor = document.get("cursor")
    messages = document.get("messages", {})
    if cursor is not None and not isinstance(cursor, str):
        raise ValueError("mail checkpoint cursor must be a string")
    if not isinstance(messages, dict):
        raise ValueError("mail checkpoint must hold a 'messages' object")
    for identifier, record in messages.items():
        if not isinstance(record, dict) or not isinstance(record.get("received_at"), str):
            raise ValueError("mail checkpoint entry for " + identifier + " is invalid")
    return {"cursor": cursor,
            "messages": {identifier: {"received_at": record["received_at"],
                                     "outcome": record.get("outcome")}
                         for identifier, record in messages.items()}}


def _write(path, document):
    """Write atomically: unique tmp name per process, then a POSIX rename."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    body = {"version": 1, "cursor": document["cursor"], "messages": document["messages"]}
    tmp = path + ".tmp." + str(os.getpid())
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(body, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
