"""Verify saved fellowship leads against locally approved exact public pages."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from fellowships import GENERATED_FILE, SEASON_MONTH, intake_label
from fellowships_discovery import _data_dir, load_discovery, write_private_json
from fellowships_research import NoRedirect, SEARXNG_URL_ENV, TOPICS, search_public

APPROVALS = 'verification-approvals.json'
EXTRACTOR_ENV = 'FELLOWSHIPS_EXTRACTOR_ARGV'
PAGE_LIMIT = 8192
HTML_LIMIT = 512_000
BLOCK_LIMIT = 160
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
    with opener.open(Request(url, headers={'Accept': 'text/html, text/plain'}), timeout=8) as response:
        if response.status != 200:
            raise ValueError('expected HTTP 200')
        media_type = response.headers.get_content_type()
        if (media_type not in {'text/html', 'text/plain'} or not response.headers.get('Content-Type')
                or response.headers.get('Content-Encoding', 'identity').lower() != 'identity'
                or response.headers.get_content_charset() not in (None, 'utf-8', 'us-ascii')):
            return None  # Unsupported representation, not proof of eligibility.
        limit = HTML_LIMIT if media_type == 'text/html' else PAGE_LIMIT
        raw = response.read(limit + 1)
        if len(raw) > limit or response.length not in (None, 0):
            raise ValueError('page exceeds the byte limit or is incomplete')
    return raw.decode('utf-8')


class PageBlocks(HTMLParser):
    """Collect bounded text blocks from a single HTML main landmark."""

    headings = frozenset(f'h{level}' for level in range(1, 7))
    boundaries = headings | {'p', 'li', 'dt', 'dd', 'td', 'th', 'div', 'section', 'article', 'br', 'a'}
    excluded = {'script', 'style', 'template', 'noscript', 'svg', 'iframe', 'nav', 'footer', 'aside'}
    void = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param',
            'source', 'track', 'wbr'}

    def __init__(self, url):
        super().__init__()
        self.url = url
        self.host = exact_https(url)
        self.blocks = []
        self.parts = []
        self.kind = 'text'
        self.href = None
        self.skipped = []
        self.active = False
        self.landmarks = 0
        self.finished = False
        self.has_base = False

    def flush(self):
        quote = ' '.join(''.join(self.parts).split())
        if quote:
            if len(self.blocks) >= BLOCK_LIMIT or len(quote) > 1000:
                raise ValueError('HTML text exceeds block limits')
            block = {'kind': self.kind, 'quote': quote}
            if self.href:
                block['url'] = self.href
            self.blocks.append(block)
        self.parts.clear()
        self.kind, self.href = 'text', None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'base':
            self.has_base = True
        if self.skipped or tag in self.excluded or 'hidden' in attrs or attrs.get('aria-hidden') == 'true':
            if tag not in self.void:
                self.skipped.append(tag)
            return
        if tag == 'main':
            self.landmarks += 1
            self.active = True
        if self.active and tag in self.boundaries:
            self.flush()
            if tag in self.headings or tag == 'a':
                self.kind = tag
            href = attrs.get('href') if tag == 'a' else None
            if href and not any(ord(c) <= 32 for c in href):
                try:
                    resolved = urljoin(self.url, href)
                    if exact_https(resolved) == self.host:
                        self.href = resolved
                except ValueError:
                    pass

    def handle_endtag(self, tag):
        if self.skipped:
            if self.skipped[-1] == tag:
                self.skipped.pop()
            return
        if self.active and (tag in self.boundaries or tag == 'main'):
            self.flush()
            if tag == 'main':
                self.active = False
                self.finished = True

    def handle_data(self, data):
        if self.active and not self.skipped:
            self.parts.append(data)


def html_draft(lead, url, text, stamp, argv):
    if len(text.encode('utf-8')) > HTML_LIMIT:
        return None
    parser = PageBlocks(url)
    try:
        parser.feed(text)
        parser.close()
    except ValueError:
        return None
    blocks = parser.blocks
    if parser.landmarks != 1 or not parser.finished or parser.has_base or not blocks:
        return None
    result = extractor_reply({'version': 2, 'blocks': blocks}, argv)
    fields = {'program', 'intake', 'paid_research', 'window', 'deadline', 'application'}
    if (not isinstance(result, dict) or set(result) != {'version', 'evidence'}
            or type(result['version']) is not int or result['version'] != 2
            or not isinstance(result['evidence'], dict)):
        raise ValueError('invalid HTML extractor response')
    claims = result['evidence']
    if set(claims) != fields | {'eligibility'}:
        raise ValueError('invalid HTML evidence fields')
    rules = claims['eligibility']
    if (not isinstance(rules, list) or not 1 <= len(rules) <= len(blocks)
            or any(type(i) is not int or not 0 <= i < len(blocks) for i in rules + [claims[k] for k in fields])):
        return None
    intake = lead.get('intake')
    if (not isinstance(intake, dict) or not isinstance(intake.get('season'), str)
            or intake['season'] not in SEASON_MONTH
            or type(intake.get('year')) is not int or not 2000 <= intake['year'] <= 2099):
        return None
    application = blocks[claims['application']]
    if (blocks[claims['program']]['kind'] != 'h1' or blocks[claims['program']]['quote'] != lead.get('program')
            or blocks[claims['intake']]['quote'] != intake_label(intake) or 'url' not in application):
        return None
    sections = [i for i, block in enumerate(blocks) if block['kind'] in parser.headings
                and block['quote'].casefold() in {'eligibility', 'eligibility criteria', 'qualifications'}]
    if len(sections) != 1:
        return None
    start = sections[0]
    end = next((i for i in range(start + 1, len(blocks))
                if blocks[i]['kind'] in parser.headings and blocks[i]['kind'] <= blocks[start]['kind']), len(blocks))
    if rules != list(range(start + 1, end)):
        return None
    grounded = {key: evidence(url, blocks[claims[key]]['quote'], stamp) for key in sorted(fields)}
    grounded['application']['url'] = application['url']
    grounded['eligibility_heading'] = evidence(url, blocks[start]['quote'], stamp)
    grounded['eligibility'] = [evidence(url, blocks[i]['quote'], stamp) for i in rules]
    return {'id': lead['id'], 'status': 'unverified', 'evidence': grounded}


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


def extractor_reply(request, argv):
    reply = subprocess.run(argv, input=json.dumps(request).encode(),
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45, check=True)
    if len(reply.stdout) > RESPONSE_LIMIT:
        raise ValueError('extractor response exceeds limit')
    return json.loads(reply.stdout, object_pairs_hook=unique_keys)


def extract(texts, argv):
    result = extractor_reply({'version': 1, 'pages': texts}, argv)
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
    records, texts, drafts = [], [], []
    for lead_id, approval in approvals.items():
        if lead_id not in leads:
            continue
        url = approval['official']
        text = fetch(url)
        stamp = clock()
        if isinstance(text, str) and text.lstrip('\ufeff \r\n\t').startswith('<'):
            draft = html_draft(leads[lead_id], url, text, stamp, argv)
            if draft is not None:
                drafts.append(draft)
            continue
        checked = candidate(leads[lead_id], approval, page_lines(text), stamp, fetch, search, clock)
        if checked is not None:
            record, fallback_text = checked
            records.append(record)
            texts.append(text)
            if fallback_text is not None:
                texts.append(fallback_text)
    if texts:
        extract(texts, argv)
    write_private_json(directory / GENERATED_FILE, {'opportunities': records, 'drafts': drafts})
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
