"""The read-only Proton adapter behind the Fellowships intake (ticket #10).

ProtonLite is the installed API client. This module wraps one Proton label in a
narrow read-only view: it lists summaries and reads bodies, and nothing else.
The intake in :mod:`fellowships_mail` stays the only code that decides a status.

The scan is new-only. The first run records the latest arrival second and the
IDs it sees in that second, without reading bodies. An empty label
has no arrival to anchor, so that run records the poll's whole UTC second as a
start watermark: an arrival in or after that second is read on the next run. A
scan that cannot see the whole span it was asked for raises :class:`ScanError`,
and the intake then leaves the cursor where it was.

Run it once per schedule::

    /path/to/uv/tools/protonlite/bin/python -m fellowships_mail_proton

ProtonLite lives in its own uv tool environment, so a scheduled run must use that
interpreter; the module imports it only when it opens a session.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from functools import partial
from urllib.parse import quote

import fellowships_classify
import fellowships_mail

DEFAULT_LABEL = "inbox"
PAGE_LIMIT = 150
PAGE_CAP = 100
LINK_ROOT = "https://mail.proton.me/u/0/all-mail/"
SESSION_ENV = "FELLOWSHIPS_PROTON_SESSION"
LABEL_ENV = "FELLOWSHIPS_PROTON_LABEL"

SKIPPED = "skipped"


class ScanError(RuntimeError):
    """The scan was not complete, so the intake must not move its cursor."""


def arrival(epoch):
    """Return a message time as an ISO-8601 UTC stamp, the cursor's own format."""
    if not isinstance(epoch, int) or isinstance(epoch, bool):
        raise ScanError("a message time must be a whole epoch second, not " + repr(epoch))
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def boundary(stamp):
    """Return the cursor as epoch seconds. An unreadable cursor stops the scan."""
    if stamp is None:
        return None
    try:
        moment = datetime.fromisoformat(stamp)
    except (TypeError, ValueError) as error:
        raise ScanError("the checkpoint cursor is not a timestamp: " + repr(stamp)) from error
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def start_watermark(moment):
    """Return the whole UTC second an empty-label run starts from.

    The stamp is floored, never rounded up, so an arrival in that same second
    comes back on the next scan and no message is lost at the boundary.
    """
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def thread_link(summary):
    """Return the stable https link to a message thread, or None without one.

    The thread id is the anchor Proton keeps across a keyword search, so the link
    still finds the message when the operator opens it later.
    """
    thread = getattr(summary, "conversation_id", "") or ""
    if not isinstance(thread, str) or not thread.strip():
        return None
    return LINK_ROOT + quote(thread.strip(), safe="")


class ProtonInbox:
    """One Proton label, seen through the two read calls the intake needs."""

    def __init__(self, client, *, label=DEFAULT_LABEL,
                 page_limit=PAGE_LIMIT, page_cap=PAGE_CAP, skipped_ids=()):
        self.client = client
        self.skipped_ids = frozenset(skipped_ids)
        self.label = label
        self.page_limit = min(max(int(page_limit), 1), PAGE_LIMIT)
        self.page_cap = min(max(int(page_cap), 1), PAGE_CAP)

    def anchor(self):
        """Return the latest second and its known IDs without reading any bodies."""
        first = self.client.list_messages(label=self.label, limit=self.page_limit, page=0)
        if not first:
            return None
        latest = max(summary.time for summary in first)
        return arrival(latest), {summary.id for summary in self._scan(latest, first=first)
                                 if summary.time == latest}

    def fetch_messages(self, since=None):
        """Return the messages after the cursor, oldest first.

        A message that arrived in the same second as the cursor comes back, so a
        second arrival in that second cannot be lost; the checkpoint drops the
        one it already handled.
        """
        if since is None:
            raise ScanError("no checkpoint cursor yet; seed the checkpoint first")
        found = self._scan(boundary(since))
        rows = [self._message(summary) for summary in found if summary.id not in self.skipped_ids]
        return sorted(rows, key=lambda row: (row["received_at"], row["id"]))

    def find_past_messages(self, intake_subject):
        """Read history for one intake using its distinctive subject phrase.

        The caller supplies the intake-specific phrase from trusted data, not
        a generic program name. This searches only the configured label and
        cannot recover mail without the phrase in its subject. It does not
        touch the poll cursor or decide which intake gets a status update.
        """
        if not isinstance(intake_subject, str) or not intake_subject.strip():
            raise ValueError("history requires an intake-specific subject phrase")
        subject = intake_subject.strip()
        matches = re.compile(r"(?<!\w)" + re.escape(subject) + r"(?!\w)", re.IGNORECASE)
        found = {}
        pages = set()
        for page in range(self.page_cap):
            batch = self.client.list_messages(label=self.label, subject=subject,
                                              limit=self.page_limit, page=page)
            signature = tuple(summary.id for summary in batch)
            if signature in pages:
                raise ScanError("Proton returned a repeated history page; lookup is incomplete")
            pages.add(signature)
            for summary in batch:
                if matches.search(summary.subject or ""):
                    found[summary.id] = summary
            if len(batch) < self.page_limit:
                rows = [self._message(summary) for summary in found.values()]
                return sorted(rows, key=lambda row: (row["received_at"], row["id"]))
        raise ScanError("Proton history reached the page cap; lookup is incomplete")

    def _scan(self, since, first=None):
        seen = set()
        found = []
        for page in range(self.page_cap):
            batch = (first if page == 0 and first is not None else
                     self.client.list_messages(label=self.label, limit=self.page_limit, page=page))
            signature = tuple(summary.id for summary in batch)
            if signature in seen:
                raise ScanError("Proton handed back repeated page " + str(page)
                                + "; the scan is incomplete")
            seen.add(signature)
            found.extend(batch)
            if len(batch) < self.page_limit:
                break
            if all(summary.time < since for summary in batch):
                break
        else:
            raise ScanError("Proton paging reached " + str(self.page_cap)
                            + " pages; the scan is incomplete")
        return [summary for summary in found if summary.time >= since]

    def _message(self, summary):
        identifier = summary.id
        try:
            read = self.client.read_message(identifier, decrypt=True)
            body = read.text
        except Exception as error:
            raise ScanError("could not read message " + identifier + ": " + str(error)) from error
        return {
            "id": identifier,
            "received_at": arrival(summary.time),
            "sender": str(summary.sender),
            "subject": summary.subject or "",
            "body": body or "",
            "link": thread_link(summary),
        }


def proton_client(session=None):
    """Open the configured Proton session. Credentials stay inside ProtonLite."""
    from protonlite.client import ProtonMail

    if session:
        return ProtonMail.from_session(session_path=session)
    return ProtonMail.from_session()


def main(argv=None, *, open_client=None, now=None, out=None, err=None):
    """Check for new receipts once and report the outcome as JSON."""
    parser = argparse.ArgumentParser(
        prog="fellowships_mail_proton",
        description="Read new Fellowships receipts from a Proton label.")
    parser.add_argument("--data-dir", help="the folder that holds source.json and status.json")
    parser.add_argument("--label", help="the Proton label to read (default: " + DEFAULT_LABEL + ")")
    parser.add_argument("--session", help="the ProtonLite session file to use")
    parser.add_argument("--mistral-fallback", action="store_true",
                        help="send redacted unclear application mail to Mistral (requires MISTRAL_API_KEY)")
    args = parser.parse_args(argv)

    report = sys.stdout if out is None else out
    problems = sys.stderr if err is None else err
    opener = proton_client if open_client is None else open_client
    session = args.session or os.environ.get(SESSION_ENV) or None
    label = args.label or os.environ.get(LABEL_ENV) or DEFAULT_LABEL

    classifier = None
    if args.mistral_fallback:
        api_key = os.environ.get("MISTRAL_API_KEY", "").strip()
        if not api_key:
            problems.write("--mistral-fallback requires MISTRAL_API_KEY\n")
            return 1
        classifier = partial(fellowships_classify.classify_mistral, api_key=api_key)

    try:
        checkpoint = fellowships_mail.load_checkpoint(args.data_dir)
        skipped_ids = [identifier for identifier, entry in checkpoint["messages"].items()
                       if entry["outcome"] == "skipped"]
        adapter = ProtonInbox(opener(session), label=label, skipped_ids=skipped_ids)
        if checkpoint["cursor"] is None:
            anchor = adapter.anchor()
            if anchor is not None:
                cursor, known_ids = anchor
                fellowships_mail.seed_checkpoint(cursor, data_dir=args.data_dir, known_ids=known_ids)
                document = {"seeded": True, "cursor": cursor, "results": []}
                json.dump(document, report, indent=2, sort_keys=True)
                report.write("\n")
                return 0
            watermark = start_watermark(now or datetime.now(timezone.utc))
            fellowships_mail.seed_checkpoint(watermark, None, args.data_dir)
            document = {"seeded": True, "cursor": watermark, "results": []}
            json.dump(document, report, indent=2, sort_keys=True)
            report.write("\n")
            return 0
        intake = fellowships_mail.run_intake(adapter, data_dir=args.data_dir, now=now,
                                             classifier=classifier)
    except Exception as error:
        problems.write("fellowships intake failed: " + type(error).__name__
                       + ": " + str(error) + "\n")
        return 1

    document = {"seeded": False,
                "checked_at": intake["checked_at"],
                "cursor": fellowships_mail.load_checkpoint(args.data_dir)["cursor"],
                "results": intake["results"]}
    json.dump(document, report, indent=2, sort_keys=True)
    report.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
