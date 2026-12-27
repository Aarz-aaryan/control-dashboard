"""Verify saved fellowship leads against locally approved exact public pages."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from http.client import HTTPException, HTTPSConnection
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from fellowships import GENERATED_FILE, SEASON_MONTH, intake_label
from fellowships_discovery import _data_dir, load_discovery, write_private_json
from fellowships_research import NoRedirect, SEARXNG_URL_ENV, TOPICS, search_public

APPROVALS = 'verification-approvals.json'
EXTRACTOR_ENV = 'FELLOWSHIPS_EXTRACTOR_ARGV'
PAGE_LIMIT = 8192
LEAD_LIMIT = 8
RESPONSE_LIMIT = 256_000
REFERRALS = {
    'Citizenship: see authoritative guidance': ('citizenship', 'citizenship'),
    'Graduation year: see authoritative guidance': ('graduation-year', 'graduation_year'),
}


def exact_https(url):
    if not isinstance(url, str) or not url.isascii() or any(ord(c) <= 32 or ord(c) >= 127 for c in url):
        raise ValueError('expected an exact public HTTPS URL')
    parts = urlsplit(url)
    host = parts.hostname or ''
    if (parts.scheme != 'https' or parts.netloc != host or not parts.path.startswith('/')
            or '#' in url or '\\' in url or not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', host)):
        raise ValueError('expected an exact public HTTPS URL')
    return host


class PublicConnection(HTTPSConnection):
    def connect(self):
        # Check every answer; connect to the checked address, not a second DNS lookup.
        addresses = socket.getaddrinfo(self.host, self.port, family=socket.AF_INET, type=socket.SOCK_STREAM)
        for _, _, _, _, address in addresses:
            ip = ipaddress.ip_address(address[0])
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise ValueError('approved host did not resolve exclusively to public addresses')
        if not addresses:
            raise ValueError('approved host has no addresses')
        family, kind, proto, _, address = addresses[0]
        with_socket = socket.socket(family, kind, proto)
        try:
            with_socket.settimeout(self.timeout)
            with_socket.connect(address)
            self.sock = self._context.wrap_socket(with_socket, server_hostname=self.host)
        except BaseException:
            with_socket.close()
            raise


class PublicHTTPS(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(PublicConnection, req)


def fetch_page(url):
    exact_https(url)
    opener = build_opener(ProxyHandler({}), NoRedirect(), PublicHTTPS())
    with opener.open(Request(url, headers={'Accept': 'text/plain'}), timeout=8) as response:
        if response.status != 200:
            raise ValueError('expected HTTP 200')
        if (response.headers.get_content_type() != 'text/plain' or not response.headers.get('Content-Type')
                or response.headers.get('Content-Encoding', 'identity').lower() != 'identity'
                or response.headers.get_content_charset() not in (None, 'utf-8', 'us-ascii')):
            return None  # Unsupported representation, not proof of eligibility.
        raw = response.read(PAGE_LIMIT + 1)
        if len(raw) > PAGE_LIMIT or response.length not in (None, 0):
            raise ValueError('page exceeds the byte limit or is incomplete')
    return raw.decode('utf-8')


def page_lines(text):
    if text is None:
        return []
    if not isinstance(text, str) or len(text.encode('utf-8')) > PAGE_LIMIT:
        raise ValueError('invalid or oversized page')
    lines = text.removesuffix('\n').split('\n')
    if not all(line.isprintable() and 0 < len(line) <= 400 for line in lines):
        return []
    return lines


def requirement(line):
    if match := re.fullmatch(r'Citizenship: ([A-Z]{2}(?:, [A-Z]{2})*)', line):
        return {'label': line, 'field': 'citizenship', 'check': 'in', 'values': match[1].split(', ')}
    if match := re.fullmatch(r'Graduation year at most: (20[0-9]{2})', line):
        return {'label': line, 'field': 'graduation_year', 'check': 'max', 'value': int(match[1])}
    return None


def candidate(lead, approval, lines, stamp, fetch, search, clock):
    url = approval['official']
    intake = lead.get('intake')
    if (not isinstance(intake, dict) or set(intake) != {'season', 'year'}
            or not isinstance(intake['season'], str) or intake['season'] not in SEASON_MONTH
            or type(intake['year']) is not int or not 2000 <= intake['year'] <= 2099):
        return None
    title = lead.get('program')
    if (not isinstance(title, str) or not 1 <= len(title) <= 300 or not title.strip()
            or len(lines) < 9 or lines[0] != f'Program: {title}'
            or not lines[1].startswith('Organisation: ') or not lines[1][14:].strip()
            or lines[2:5] != [f'Intake: {intake_label(intake)}', 'Placement: paid research', 'Applications: open']
            or lines[7] != 'Eligibility (complete):'):
        return None
    date_match = re.fullmatch(r'Deadline \(UTC\): ([0-9]{4}-[0-9]{2}-[0-9]{2})', lines[5])
    if not date_match or not lines[6].startswith('Apply: '):
        return None
    application = lines[6][7:]
    host = exact_https(url)
    try:
        if date.fromisoformat(date_match[1]) < stamp.date() or exact_https(application) != host:
            return None
    except ValueError:
        return None
    links = lead.get('source_urls')
    if not isinstance(links, list) or not links or len(links) > 10:
        return None
    try:
        for link in links:
            exact_https(link)
    except ValueError:
        return None
    rules, gap, fields = [], None, set()
    for line in lines[8:]:
        rule = requirement(line)
        if rule:
            field = rule['field']
            rule['evidence'] = evidence(url, line, stamp)
            rules.append(rule)
        elif gap is None and line in REFERRALS:
            topic, field = REFERRALS[line]
            gap = topic, field, line
        else:
            return None
        if field in fields:
            return None
        fields.add(field)
    fallback_text = None
    if gap:
        topic, field, referral = gap
        approved = approval.get('fallback', [])
        if not approved or search is None:
            return None
        urls, degraded = search(f'{title} {intake_label(intake)}', topic)
        if degraded:
            raise ValueError('targeted search reported unresponsive engines')
        matches = set(approved).intersection(urls)
        if len(matches) != 1:
            return None
        fallback_url = matches.pop()
        fallback_text = fetch(fallback_url)
        fallback_stamp = clock()
        fallback_lines = page_lines(fallback_text)
        if len(fallback_lines) != 3 or fallback_lines[:2] != [lines[0], lines[2]]:
            return None
        rule = requirement(fallback_lines[2])
        if not rule or rule['field'] != field:
            return None
        rule['evidence'] = {**evidence(fallback_url, rule['label'], fallback_stamp), 'method': 'targeted_web'}
        rule['referral_evidence'] = evidence(url, referral, stamp)
        rules.append(rule)
    return {'id': lead['id'], 'title': title, 'organisation': lines[1][14:],
            'official_domain': host, 'official_url': url, 'application_url': application,
            'intake': intake, 'paid': True, 'research': True, 'application_window': 'open',
            'deadline': date_match[1], 'deadline_timezone': 'UTC', 'lead_urls': links,
            'reviewed_at': stamp.isoformat(), 'paid_evidence': evidence(url, lines[3], stamp),
            'intake_evidence': evidence(url, lines[2], stamp),
            'window_evidence': evidence(url, lines[4], stamp),
            'deadline_evidence': evidence(url, lines[5], stamp),
            'application_evidence': evidence(url, lines[6], stamp), 'requirements': rules}, fallback_text


def evidence(url, quote, stamp):
    return {'source_url': url, 'quote': quote, 'retrieved_at': stamp.isoformat()}


def extract(texts, argv):
    reply = subprocess.run(argv, input=json.dumps({'version': 1, 'pages': texts}).encode(),
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45, check=True)
    if len(reply.stdout) > RESPONSE_LIMIT:
        raise ValueError('extractor response exceeds limit')
    result = json.loads(reply.stdout, object_pairs_hook=unique_keys)
    if (not isinstance(result, dict) or set(result) != {'version', 'quotes'}
            or type(result['version']) is not int or result['version'] != 1
            or result['quotes'] != [page_lines(text) for text in texts]):
        raise ValueError('extractor did not return every exact page line in order')


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_keys)


def run(directory, fetch, search, clock):
    approvals = read_json(directory / APPROVALS)
    if not isinstance(approvals, dict) or len(approvals) > LEAD_LIMIT:
        raise ValueError('expected at most eight lead approvals')
    for approval in approvals.values():
        if not isinstance(approval, dict) or 'official' not in approval or set(approval) - {'official', 'fallback'}:
            raise ValueError('expected one exact official URL per approved lead')
        exact_https(approval['official'])
        fallback = approval.get('fallback', [])
        if not isinstance(fallback, list) or len(fallback) > 3:
            raise ValueError('expected at most three fallback URLs per approved lead')
        for url in fallback:
            exact_https(url)
        if approval['official'] in fallback or len(set(fallback)) != len(fallback):
            raise ValueError('duplicate URLs in lead approval')
    argv = json.loads(os.environ.get(EXTRACTOR_ENV, 'null'))
    if (not isinstance(argv, list) or not argv or not all(isinstance(arg, str) and arg for arg in argv)
            or not os.path.isabs(argv[0])):
        raise ValueError(f'set {EXTRACTOR_ENV} to a JSON argv array with an absolute executable')
    discovery = load_discovery(directory)
    if discovery is None:
        raise ValueError('save discovery.json first')
    leads = {}
    for lead in discovery['leads']:
        if lead['id'] in leads:
            raise ValueError('duplicate discovery lead ID')
        leads[lead['id']] = lead
    records, texts = [], []
    for lead_id, approval in approvals.items():
        if lead_id not in leads:
            continue
        url = approval['official']
        text = fetch(url)
        checked = candidate(leads[lead_id], approval, page_lines(text), clock(), fetch, search, clock)
        if checked is not None:
            record, fallback_text = checked
            records.append(record)
            texts.append(text)
            if fallback_text is not None:
                texts.append(fallback_text)
    if texts:
        extract(texts, argv)
    write_private_json(directory / GENERATED_FILE, {'opportunities': records})
    return {'verified': len(records), 'held': len(leads) - len(records)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir')
    parser.add_argument('--replay', type=Path, help='Use only synthetic local page captures')
    parser.add_argument('--now', help='Fixed UTC timestamp (replay only)')
    args = parser.parse_args(argv)
    try:
        fetch, clock = fetch_page, lambda: datetime.now(timezone.utc)
        search = search_public if os.environ.get(SEARXNG_URL_ENV) else None
        if args.replay:
            fixture = read_json(args.replay)
            if not isinstance(fixture, dict) or not isinstance(fixture.get('pages'), dict):
                raise ValueError('expected replay pages keyed by exact URL')
            results = fixture.get('search', {})
            if not isinstance(results, dict) or any(
                    not isinstance(urls, list) or not all(isinstance(url, str) for url in urls)
                    for urls in results.values()):
                raise ValueError('expected replay search results keyed by fixed terms')
            fetch = fixture['pages'].__getitem__
            search = lambda title, topic: (results.get(TOPICS[topic], []), False)
        if args.now:
            if not args.replay:
                raise ValueError('--now requires --replay')
            stamp = datetime.fromisoformat(args.now)
            if stamp.utcoffset() != timezone.utc.utcoffset(None):
                raise ValueError('--now must be UTC')
            clock = lambda: stamp
        summary = run(_data_dir(args.data_dir), fetch, search, clock)
    except (OSError, ValueError, HTTPException, subprocess.SubprocessError, KeyError, TypeError, RecursionError):
        print('verification failed; generated evidence unchanged. Check approvals, saved leads, pages, and extractor.',
              file=sys.stderr)
        return 2
    print(json.dumps(summary))
    return 0


if __name__ == '__main__':
    sys.exit(main())
