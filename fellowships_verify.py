"""Verify saved fellowship leads against locally approved exact public pages."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
import ipaddress
import json
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from fellowships import GENERATED_FILE, OPENLAB_ID, SEASON_MONTH, _review_stamp, application_window_at, intake_label
from fellowships_discovery import (
    APPROVALS, MAX_ORGANIZER_LINKS, OPENLAB_TITLE, OPENLAB_URL, _data_dir, load_discovery, organizer_location,
    write_private_json,
)
from fellowships_research import NoRedirect, SEARXNG_URL_ENV, TOPICS, search_endpoint, search_public

EXTRACTOR_ENV = 'FELLOWSHIPS_EXTRACTOR_ARGV'
ORGANIZER_ALLOWLIST = 'verification-organizers.json'
PAGE_LIMIT = 8192
HTML_LIMIT = 512_000
BLOCK_LIMIT = 160
LEAD_LIMIT = 8
REQUEST_LIMIT = 1_000_000
RESPONSE_LIMIT = 256_000
EXTRACTOR_TIMEOUT = 45
LEAD_SECONDS = 60
REFERRALS = {
    'Citizenship: see authoritative guidance': ('citizenship', 'citizenship'),
    'Graduation year: see authoritative guidance': ('graduation-year', 'graduation_year'),
}
HTML_REFERRALS = {**REFERRALS, 'Enrollment: see authoritative guidance': ('enrollment', 'currently_enrolled')}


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
        if response.status != 200 or 'Refresh' in response.headers:
            raise ValueError('expected HTTP 200 without a redirect')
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
    typed = headings | {'a', 'p', 'li'}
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
            if tag in self.typed:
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


class PromotionBlocks(PageBlocks):
    """Mark unconsumed or ambiguous HTML ineligible for promotion, not for drafts."""

    containers = {'main', 'section', 'article', 'div', 'header', 'footer'}
    inline = {'span', 'em', 'strong', 'b', 'i', 'small'}
    text_tags = PageBlocks.headings | {'p', 'li', 'a'}
    metadata = {'meta', 'link', 'title'}

    def __init__(self, url):
        super().__init__(url)
        self.stack = []
        self.covered = True

    def handle_starttag(self, tag, attrs):
        if self.covered:
            parent = self.stack[-1] if self.stack else None
            keys = {key for key, _ in attrs}
            allowed = {'id', 'class', 'lang', 'dir'} | ({'href'} if tag == 'a' else set())
            parents = {
                'html': {None}, 'head': {'html'}, 'body': {'html', None},
                'main': {'body', None, 'div'}, 'a': self.containers | {'p', 'li'},
                'li': {'ul', 'ol'},
            }
            if tag in self.metadata:
                refresh = tag == 'meta' and (dict(attrs).get('http-equiv') or '').strip().lower() == 'refresh'
                valid = parent == 'head' and not refresh
            elif tag in parents:
                valid = parent in parents[tag]
            elif tag in self.containers:
                valid = parent in self.containers | {'body', None}
            elif tag in self.headings | {'p', 'ul', 'ol'}:
                valid = parent in self.containers
            elif tag in self.inline:
                valid = parent in self.inline | self.text_tags
            else:
                valid = False
            self.covered = (valid and len(keys) == len(attrs) and len(self.stack) < 32
                            and (tag in {'link', 'meta'} or keys <= allowed))
            if self.covered and tag not in self.void:
                self.stack.append(tag)
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.covered:
            if not self.stack or self.stack[-1] != tag:
                self.covered = False
            else:
                self.stack.pop()
        super().handle_endtag(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.void:
            self.covered = False
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.covered and data.strip():
            if self.stack and self.stack[-1] == 'title':
                pass
            elif not self.active or not self.stack or self.stack[-1] not in self.text_tags | self.inline:
                self.covered = False
        super().handle_data(data)


OPENLAB_INTAKE = {'season': 'summer', 'year': 2027}
OPENLAB_DEGREE = ('You are a Bachelor’s or Master’s student (not a PhD candidate) with a strong computing '
                  'profile and you have completed at least 6 semesters (3 academic years) of full-time '
                  'university studies in one of these fields by the start of the summer.')
OPENLAB_PRIOR = ('You have not worked at CERN for more than 3 months under any other status, and you '
                 'have not previously participated in the Summer Student Programme at CERN.')
OPENLAB_ENGLISH = 'You have a good knowledge of English.'
OPENLAB_ENROLLMENT = ('You remain enrolled as a full-time student during your summer at CERN '
                      '(between June and the end of September, depending on the contract duration).')
OPENLAB_NATIONALITIES = '· Candidates of all nationalities are welcome to apply for this OPENLAB Summer Student Programme.'
OPENLAB_QUALIFICATIONS = [
    ('h2', 'Qualifications'), ('p', 'Be sure to meet the eligibility criteria:'),
    ('li', OPENLAB_DEGREE), ('li', OPENLAB_PRIOR), ('li', OPENLAB_ENGLISH), ('li', OPENLAB_ENROLLMENT),
    ('p', OPENLAB_NATIONALITIES),
    ('p', 'You will need these documents (in English of French) to complete your application:'),
    ('li', 'Your CV.'), ('li', 'An academic reference letter (dated less than 12 months).'),
    ('li', 'An official academic transcript.'),
    ('li', 'Certificate of Enrolment covering the full internship period '
           '(between June and the end of September, depending on the contract duration).'),
    ('li', 'Any document you consider relevant to your application.'),
]
OPENLAB_FIELD = 'You are currently pursuing a degree in IT, Computer Science or related field.'
OPENLAB_RESEARCH = 'Contribute to a technical or scientific project within a computing team at CERN.'
OPENLAB_TEAMWORK = 'Ability to communicate and work in a team.'
OPENLAB_IDEAL_START = 'Ideal Start Date: 21/6/27'
OPENLAB_DURATION = 'Contract duration (in months): 2'
OPENLAB_PAID = 'A 94 CHF per calendar day (tax free) subsistence allowance.'
OPENLAB_DEADLINE = 'Application Deadline: 21/01/27 at 23:59 (Geneva time)'
OPENLAB_CUTOFF = '2027-01-21T23:59:00+01:00'
OPENLAB_JOB = [
    ('h2', 'Job Description'), ('p', 'What you will do?'),
    ('p', 'You will spend your summer where science, technology and innovation meet. You will join a '
          'multicultural team, contribute to real projects, and take part in a programme designed to expand '
          'your knowledge and curiosity. If selected, you’ll work alongside experts and students from around '
          'the world, making this a summer like nowhere else on Earth.'),
    ('p', 'Your responsibilities:'), ('li', OPENLAB_RESEARCH),
    ('li', 'Learn from lectures delivered by world-leading scientists and specialists.'),
    ('li', 'Take part in discussions, workshops and visits to CERN’s unique facilities.'),
    ('li', 'Share your learning and experience with peers from a wide range of backgrounds.'),
    ('p', 'Your profile:'), ('li', OPENLAB_FIELD),
    ('li', 'You are curious, motivated and eager to learn through hands-on work.'),
    ('li', 'You enjoy collaborating with others in an international environment.'),
    ('li', 'You are open to exploring new ideas and perspectives.'),
    ('p', 'Your skills:'), ('li', 'Fundamental understanding of your field of study.'),
    ('li', 'Enthusiasm, curiosity and a proactive approach to learning.'),
    ('li', OPENLAB_TEAMWORK),
    ('li', 'Adaptability, openness and a collaborative mindset.'),
]
OPENLAB_ADDITIONAL = [
    ('h2', 'Additional Information'), ('p', OPENLAB_DEADLINE), ('p', 'Employment Conditions:'),
    ('li', OPENLAB_IDEAL_START), ('li', 'Weekly Hours: 40'),
    ('li', OPENLAB_DURATION), ('li', 'Job Flexibility: Fully Onsite'),
    ('p', 'Global Benefits'), ('li', OPENLAB_PAID),
    ('li', 'Coverage by CERN’s comprehensive Health Insurance scheme (contribution already deducted from '
           'allowance). The few students who are paid directly from a national funding agency have to come '
           'to CERN with their own insurance coverage.'),
    ('li', 'Travel expenses to Geneva upon joining CERN, depending on your individual circumstances.'),
    ('li', 'An extensive physics lecture programme (students will also be able to attend a series of IT '
           'lectures organized by Openlab).'),
    ('li', 'Assistance to find accommodation on the CERN site or nearby.'),
    ('p', 'More information about us, here:'), ('a', 'careers.cern'),
]


class OpenlabBlocks(PageBlocks):
    """Keep the observed SmartRecruiters section boundaries and list item types."""

    typed = PageBlocks.typed | {'p', 'li'}
    section_ids = {'st-jobDescription', 'st-qualifications', 'st-additionalInformation'}

    def __init__(self):
        super().__init__(OPENLAB_URL)
        self.section = None
        self.sections = {}

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if self.active and not self.skipped and tag == 'section':
            section_id = attributes.get('id')
            if self.section or section_id in self.sections:
                raise ValueError('unexpected nested or duplicate posting section')
            if section_id in self.section_ids:
                self.flush()
                self.section = section_id, len(self.blocks)
        super().handle_starttag(tag, attrs)
        if (self.active and not self.skipped and tag == 'a'
                and attributes.get('data-sr-track') == 'apply'
                and attributes.get('data-sr-track-position') == 'bottom'
                and 'js-oneclick' in (attributes.get('class') or '').split() and 'href' not in attributes):
            self.kind = 'posting-apply'

    def handle_endtag(self, tag):
        ending = self.section and self.active and not self.skipped and tag == 'section'
        super().handle_endtag(tag)
        if ending:
            section, start = self.section
            self.sections[section] = [(block['kind'], block['quote']) for block in self.blocks[start:]]
            self.section = None


def openlab_candidate(lead, text, stamp):
    if (lead.get('program') != OPENLAB_TITLE or lead.get('intake') != OPENLAB_INTAKE
            or not isinstance(text, str) or len(text.encode('utf-8')) > HTML_LIMIT):
        return None
    parser = OpenlabBlocks()
    try:
        parser.feed(text)
        parser.close()
    except ValueError:
        return None
    if (parser.landmarks != 1 or not parser.finished or parser.has_base or parser.section
            or set(parser.sections) != parser.section_ids):
        return None
    job = parser.sections['st-jobDescription']
    additional = parser.sections['st-additionalInformation']
    app = [block['quote'] for block in parser.blocks if block['kind'] == 'posting-apply']
    if ([block['quote'] for block in parser.blocks if block['kind'] == 'h1'] != [OPENLAB_TITLE]
            or [block['quote'] for block in parser.blocks if block['kind'] in parser.headings
                and block['quote'].casefold() in {'qualifications', 'eligibility', 'eligibility criteria'}]
            != ['Qualifications']
            or parser.sections['st-qualifications'] != OPENLAB_QUALIFICATIONS
            or job != OPENLAB_JOB or additional != OPENLAB_ADDITIONAL
            or app != ["I'm interested"]):
        return None

    def quote(text):
        return evidence(OPENLAB_URL, text, stamp)

    rules = [
        ('Bachelor’s or Master’s degree', 'degree_level', 'in', ['bachelor', 'master'], OPENLAB_DEGREE),
        ('Not a PhD candidate', 'phd_candidate', 'is', False, OPENLAB_DEGREE),
        ('Degree in IT, computer science or a related field', 'cern_openlab_2027_related_degree',
         'is', True, OPENLAB_FIELD),
        ('Strong computing profile', 'strong_computing_profile', 'is', True, OPENLAB_DEGREE),
        ('Three academic years of full-time study by summer', 'cern_openlab_2027_full_time_academic_years',
         'min', 3, OPENLAB_DEGREE),
        ('Full-time enrollment throughout the CERN placement', 'cern_openlab_2027_full_time_throughout',
         'is', True, OPENLAB_ENROLLMENT),
        ('Good knowledge of English', 'good_english', 'is', True, OPENLAB_ENGLISH),
        ('No CERN work over three months under another status', 'cern_worked_over_three_months',
         'is', False, OPENLAB_PRIOR),
        ('No prior CERN Summer Student Programme participation', 'cern_previous_summer_student',
         'is', False, OPENLAB_PRIOR),
        ('All nationalities welcome', None, 'unrestricted', None, OPENLAB_NATIONALITIES),
    ]
    fit = {'computing projects': quote(OPENLAB_RESEARCH), 'team collaboration': quote(OPENLAB_TEAMWORK)}
    return {
        'id': OPENLAB_ID, 'title': OPENLAB_TITLE, 'organisation': 'CERN',
        'official_domain': exact_https(OPENLAB_URL), 'official_url': OPENLAB_URL, 'application_url': OPENLAB_URL,
        'intake': OPENLAB_INTAKE, 'paid': True, 'research': True,
        'application_window': 'closed' if stamp >= datetime.fromisoformat(OPENLAB_CUTOFF) else 'open',
        'deadline': '2027-01-21', 'deadline_timezone': 'Europe/Zurich', 'deadline_at': OPENLAB_CUTOFF,
        'lead_urls': [OPENLAB_URL], 'reviewed_at': stamp.isoformat(),
        'placement_schedule': {
            'ideal_start_date': '2027-06-21', 'duration_months': 2,
            'ideal_start_evidence': quote(OPENLAB_IDEAL_START), 'duration_evidence': quote(OPENLAB_DURATION),
        },
        'experience_signals': list(fit), 'experience_evidence': fit,
        'paid_evidence': quote(OPENLAB_PAID), 'research_evidence': quote(OPENLAB_RESEARCH),
        'intake_evidence': quote(OPENLAB_TITLE), 'deadline_evidence': quote(OPENLAB_DEADLINE),
        'window_evidence': quote(app[0]), 'application_evidence': quote(app[0]),
        'eligibility_heading': quote('Qualifications'),
        'eligibility_evidence': [quote(text) for _, text in parser.sections['st-qualifications'][2:7]],
        'requirements': [{'label': label, 'field': field, 'check': check,
                          'values' if check == 'in' else 'value': limit, 'evidence': quote(source)}
                         for label, field, check, limit, source in rules],
    }


HTML_SECTIONS = {
    'about the program': 'overview', 'about the programme': 'overview', 'overview': 'overview',
    'research work': 'research', 'funding': 'funding',
    'eligibility': 'eligibility', 'eligibility criteria': 'eligibility',
    'qualifications': 'eligibility', 'who can apply': 'eligibility', 'who can apply?': 'eligibility',
    'applications': 'applications', 'how to apply': 'applications',
}
HTML_FIT = {
    'Analyze research data.': 'research data analysis',
    'Conduct laboratory experiments.': 'laboratory experiments',
    'Develop research software.': 'research software development',
}


HTML_WINDOWS = {
    'Applications are open.': 'open', 'Applications are closed.': 'closed',
    'Applications are not yet open.': 'forthcoming', 'Applications are accepted on a rolling basis.': 'rolling',
}


def html_requirement(line):
    if rule := requirement(line):
        return rule
    if match := re.fullmatch(r'Applicants must be citizens of ([A-Z]{2}(?:, [A-Z]{2})*(?:,? or [A-Z]{2})?)\.', line):
        return {'label': line, 'field': 'citizenship', 'check': 'in', 'values': re.findall(r'[A-Z]{2}', match[1])}
    if match := re.fullmatch(r'Applicants must graduate by (20[0-9]{2})\.', line):
        return {'label': line, 'field': 'graduation_year', 'check': 'max', 'value': int(match[1])}
    if line == 'Applicants must be currently enrolled students.':
        return {'label': line, 'field': 'currently_enrolled', 'check': 'is', 'value': True}
    if line == 'Applicants of all nationalities are welcome.':
        return {'label': line, 'field': None, 'check': 'unrestricted'}
    return None


def guidance_rule(lead, url, text, field):
    if not isinstance(text, str) or len(text.encode('utf-8')) > HTML_LIMIT:
        return None
    parser = PromotionBlocks(url)
    try:
        parser.feed(text)
        parser.close()
    except ValueError:
        return None
    if (not parser.covered or parser.stack or parser.landmarks != 1 or not parser.finished
            or parser.has_base or len(parser.blocks) != 4):
        return None
    title, intake, heading, clause = parser.blocks
    label = intake_label(lead['intake'])
    if (title != {'kind': 'h1', 'quote': lead['program']}
            or intake['kind'] != 'p' or intake['quote'] not in {label, f'Intake: {label}'}
            or heading['kind'] not in parser.headings - {'h1'}
            or HTML_SECTIONS.get(heading['quote'].casefold()) != 'eligibility'
            or clause['kind'] not in {'p', 'li'}):
        return None
    rule = html_requirement(clause['quote'])
    if rule and (rule['field'] == field or (field == 'citizenship' and rule['check'] == 'unrestricted')):
        return rule
    return None


class EvidenceUnavailable(Exception):
    """An external check could not supply evidence for this run."""


class DeadlineExpired(Exception):
    pass


@contextmanager
def time_limit(deadline):
    """Bound one CLI operation, including DNS and slow response bodies."""
    if deadline is None:
        yield
        return

    def expire(*_):
        raise DeadlineExpired

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DeadlineExpired
    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def checked_fetch(fetch, url):
    try:
        return fetch(url)
    except (OSError, ValueError, HTTPException) as exc:
        raise EvidenceUnavailable('Approved page fetch failed.') from exc


def targeted_page(lead, approval, topic, fetch, search):
    approved = approval.get('fallback', [])
    if not approved or search is None:
        return None
    try:
        urls, degraded = search(f"{lead['program']} {intake_label(lead['intake'])}", topic)
    except (OSError, ValueError, HTTPException, RecursionError) as exc:
        raise EvidenceUnavailable('Targeted search failed.') from exc
    if degraded:
        raise EvidenceUnavailable('Targeted search reported unresponsive engines.')
    matches = set(approved).intersection(urls)
    if not matches:
        raise EvidenceUnavailable('Targeted search returned no approved result.')
    if len(matches) != 1:
        return None
    url = matches.pop()
    return url, checked_fetch(fetch, url)


def html_candidate(lead, approval, stamp, blocks, claims, draft, proposal, fetch, search, clock):
    """Interpret every posting block independently of the model's selections."""
    url = approval['official']
    section = 'overview'
    observed = {}
    eligibility, rules, fit = [], [], {}
    research_actions = []
    seen_fields = set()
    deadline = window = gap = None
    separate_funding = False
    for i, block in enumerate(blocks):
        kind, line = block['kind'], block['quote']
        if kind == 'h1' and i == 0 and line == lead['program']:
            key = 'program'
        elif kind in PageBlocks.headings:
            section = HTML_SECTIONS.get(line.casefold()) if kind != 'h1' else None
            if section is None:
                return None
            continue
        elif section == 'eligibility':
            if kind not in {'p', 'li'}:
                return None
            rule = html_requirement(line)
            if rule is None and gap is None and line in HTML_REFERRALS:
                topic, field = HTML_REFERRALS[line]
                gap = len(rules), topic
                rule = {'label': line, 'field': field, 'check': 'referral'}
            if not rule or rule['field'] in seen_fields:
                return None
            seen_fields.add(rule['field'])
            eligibility.append(i)
            rules.append(rule)
            continue
        elif kind == 'a' and section in {'overview', 'applications'} and line in {'Apply', 'Apply now'} and 'url' in block:
            key = 'application'
        elif kind in {'p', 'li'}:
            label = intake_label(lead['intake'])
            if line in {label, f'Intake: {label}'} and section == 'overview':
                key = 'intake'
            elif section == 'overview' and re.fullmatch(
                r'(?:This is a p|P)aid research (?:internship|fellowship|studentship)\.', line
            ):
                key = 'paid_research'
            elif section in {'overview', 'funding'} and line == 'Participants receive a stipend.':
                key = 'paid_research'
                separate_funding = True
            elif section in {'overview', 'applications'} and line in HTML_WINDOWS:
                key = 'window'
                window = HTML_WINDOWS[line]
            elif section in {'overview', 'applications'} and line.startswith('Application deadline (UTC): '):
                key = 'deadline'
                match = re.fullmatch(r'Application deadline \(UTC\): (20[0-9]{2}-[0-9]{2}-[0-9]{2})', line)
                try:
                    deadline = date.fromisoformat(match[1]).isoformat() if match else None
                except ValueError:
                    return None
                if deadline is None:
                    return None
            elif section in {'overview', 'applications'} and line == 'There is no application deadline.':
                key = 'deadline'
            elif section in {'overview', 'research'} and line in HTML_FIT and HTML_FIT[line] not in fit:
                research_actions.append(i)
                fit[HTML_FIT[line]] = evidence(url, line, stamp)
                continue
            else:
                return None
        else:
            return None
        if key in observed:
            return None
        observed[key] = i
    if separate_funding:
        if not research_actions:
            return None
        observed['research'] = research_actions[0]
    if deadline is None and window != 'rolling':
        return None
    if None in seen_fields and 'citizenship' in seen_fields:
        return None
    expected_rules = [{'block': i, **{k: v for k, v in rule.items() if k != 'label'}}
                      for i, rule in zip(eligibility, rules)]
    if (claims != {**observed, 'eligibility': eligibility} or not rules
            or json.dumps(proposal, sort_keys=True) != json.dumps(expected_rules, sort_keys=True)):
        return None
    grounded = draft['evidence']
    links = lead['source_urls']
    try:
        if not 1 <= len(links) <= 10:
            return None
        for link in links:
            exact_https(link)
    except ValueError:
        return None
    for rule, proof in zip(rules, grounded['eligibility']):
        rule['evidence'] = proof
    if gap is not None:
        index, topic = gap
        result = targeted_page(lead, approval, topic, fetch, search)
        if result is None:
            return None
        fallback_url, text = result
        rule = guidance_rule(lead, fallback_url, text, rules[index]['field'])
        if rule is None:
            return None
        rule['evidence'] = {**evidence(fallback_url, rule['label'], clock()), 'method': 'targeted_web'}
        rule['referral_evidence'] = rules[index]['evidence']
        rules[index] = rule
    host = exact_https(url)
    return {
        'id': lead['id'], 'title': lead['program'], 'organisation': host,
        'official_domain': host, 'official_url': url, 'application_url': grounded['application']['url'],
        'intake': lead['intake'], 'paid': True, 'research': True,
        'application_window': window, 'deadline': deadline, 'deadline_timezone': 'UTC' if deadline else None,
        'lead_urls': links, 'reviewed_at': stamp.isoformat(), 'requirements': rules,
        'experience_signals': list(fit), 'experience_evidence': fit,
        'paid_evidence': grounded['paid_research'],
        'research_evidence': grounded.get('research', grounded['paid_research']),
        'intake_evidence': grounded['intake'], 'deadline_evidence': grounded['deadline'],
        'window_evidence': grounded['window'], 'application_evidence': grounded['application'],
        'eligibility_heading': grounded['eligibility_heading'], 'eligibility_evidence': grounded['eligibility'],
    }


def stated_intake(intake):
    return (isinstance(intake, dict) and set(intake) == {'season', 'year'}
            and isinstance(intake['season'], str) and intake['season'] in SEASON_MONTH
            and type(intake['year']) is int and 2000 <= intake['year'] <= 2099)


def html_draft(lead, approval, text, stamp, argv, fetch, search, clock):
    url = approval['official']
    if len(text.encode('utf-8')) > HTML_LIMIT:
        return None
    parser = PromotionBlocks(url)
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
    if (not isinstance(result, dict)
            or set(result) not in ({'version', 'evidence'}, {'version', 'evidence', 'rules'})
            or type(result['version']) is not int or result['version'] != 2
            or not isinstance(result['evidence'], dict)):
        raise EvidenceUnavailable('Invalid extractor response.')
    claims = result['evidence']
    if 'research' in claims:
        fields.add('research')
    if set(claims) != fields | {'eligibility'}:
        raise EvidenceUnavailable('Invalid extractor evidence fields.')
    rules = claims['eligibility']
    if (not isinstance(rules, list) or not 1 <= len(rules) <= len(blocks)
            or any(type(i) is not int or not 0 <= i < len(blocks) for i in rules + [claims[k] for k in fields])):
        return None
    intake = lead.get('intake')
    if not stated_intake(intake):
        return None
    application = blocks[claims['application']]
    if (blocks[claims['program']]['kind'] != 'h1' or blocks[claims['program']]['quote'] != lead.get('program')
            or blocks[claims['intake']]['quote'] not in {intake_label(intake), f'Intake: {intake_label(intake)}'}
            or 'url' not in application):
        return None
    sections = [i for i, block in enumerate(blocks) if block['kind'] in parser.headings
                and HTML_SECTIONS.get(block['quote'].casefold()) == 'eligibility']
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
    draft = {'id': lead['id'], 'status': 'unverified', 'evidence': grounded}
    record = None
    if parser.covered and not parser.stack and 'rules' in result:
        record = html_candidate(lead, approval, stamp, blocks, claims, draft, result['rules'], fetch, search, clock)
    return draft, record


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
        result = targeted_page(lead, approval, topic, fetch, search)
        if result is None:
            return None
        fallback_url, fallback_text = result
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
    payload = memoryview(json.dumps(request, ensure_ascii=False).encode('utf-8'))
    if len(payload) > REQUEST_LIMIT:
        raise EvidenceUnavailable('Extractor request exceeds the size limit.')
    deadline = time.monotonic() + EXTRACTOR_TIMEOUT
    output = bytearray()
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            with selectors.DefaultSelector() as ready:
                for pipe, event in ((process.stdin, selectors.EVENT_WRITE), (process.stdout, selectors.EVENT_READ)):
                    os.set_blocking(pipe.fileno(), False)
                    ready.register(pipe, event)
                while ready.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, EXTRACTOR_TIMEOUT)
                    for key, event in ready.select(remaining):
                        pipe = key.fileobj
                        if event == selectors.EVENT_WRITE:
                            payload = payload[os.write(pipe.fileno(), payload[:65536]):]
                            if payload:
                                continue
                        else:
                            chunk = os.read(pipe.fileno(), min(65536, RESPONSE_LIMIT + 1 - len(output)))
                            if chunk:
                                output.extend(chunk)
                                if len(output) > RESPONSE_LIMIT:
                                    raise EvidenceUnavailable('Extractor response exceeds the size limit.')
                                continue
                        ready.unregister(pipe)
                        pipe.close()
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
            if code:
                raise subprocess.CalledProcessError(code, argv)
        except BaseException as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if isinstance(exc, subprocess.TimeoutExpired):
                raise EvidenceUnavailable('Extractor timed out.') from exc
            if isinstance(exc, (subprocess.CalledProcessError, OSError)):
                raise EvidenceUnavailable('Extractor failed during processing.') from exc
            raise
    try:
        return json.loads(output, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise EvidenceUnavailable('Invalid extractor JSON.') from exc


def extract(texts, argv):
    result = extractor_reply({'version': 1, 'pages': texts}, argv)
    if (not isinstance(result, dict) or set(result) != {'version', 'quotes'}
            or type(result['version']) is not int or result['version'] != 1
            or result['quotes'] != [page_lines(text) for text in texts]):
        raise EvidenceUnavailable('Extractor did not return every exact page line in order.')


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_keys)


def previous_records(previous, leads, approvals, keys):
    """Match previous snapshots to current lead identities and approved URLs."""
    retained = {}
    for key in keys:
        records = previous.get(key)
        if not isinstance(records, list):
            continue
        for record in records:
            lead_id = record.get('id') if isinstance(record, dict) else None
            if not isinstance(lead_id, str) or lead_id not in approvals:
                continue
            lead, approval = leads[lead_id], approvals[lead_id]
            sources = [approval['official'], *approval.get('fallback', [])]
            rules = record.get('requirements')
            if (record.get('official_url') == sources[0] and record.get('title') == lead.get('program')
                    and record.get('intake') == lead.get('intake') and isinstance(rules, list) and rules
                    and all(isinstance(rule, dict) and isinstance(rule.get('evidence'), dict)
                            and rule['evidence'].get('source_url') in sources for rule in rules)):
                retained[lead_id] = record
    return retained


def read_optional_json(path, default):
    try:
        return read_json(path)
    except FileNotFoundError:
        return default


class InvalidGeneratedEvidence(ValueError):
    """The previous generated evidence cannot be read safely."""


def load_generated_evidence(path):
    try:
        previous = read_optional_json(path, {'opportunities': []})
    except (OSError, ValueError, RecursionError) as exc:
        raise InvalidGeneratedEvidence from exc
    if not isinstance(previous, dict) or not isinstance(previous.get('opportunities'), list):
        raise InvalidGeneratedEvidence
    for key, item_type in (('opportunities', dict), ('last_verified', dict),
                           ('drafts', dict), ('outcomes', dict), ('check_order', str)):
        items = previous.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, item_type) for item in items):
            raise InvalidGeneratedEvidence
    return previous


def organizer_scopes(directory):
    entries = read_optional_json(directory / ORGANIZER_ALLOWLIST, [])
    if not isinstance(entries, list) or len(entries) > LEAD_LIMIT:
        raise ValueError('expected at most eight organizer URL prefixes')
    scopes = set()
    for entry in entries:
        location = organizer_location(entry)
        if location is None or location[1].endswith('/') or location in scopes:
            raise ValueError('expected unique canonical organizer URL prefixes without trailing slashes')
        scopes.add(location)
    return scopes


def matching_postings(lead, scopes):
    urls = lead.get('organizer_urls', [])
    if not isinstance(urls, list) or len(urls) > MAX_ORGANIZER_LINKS:
        return set()
    matches = set()
    for url in urls:
        location = organizer_location(url)
        if location is None or url == OPENLAB_URL:
            continue
        host, path = location
        if any(host == issuer and (path == prefix or path.startswith(prefix + '/'))
               for issuer, prefix in scopes):
            matches.add(url)
    return matches


def verification_order(approvals, organizer_ids, previous):
    queue = previous.get('check_order', [])
    if not isinstance(queue, list):
        queue = []
    queue = dict.fromkeys([*(key for key in queue if isinstance(key, str) and key in approvals), *approvals])
    cern = [OPENLAB_ID] if OPENLAB_ID in approvals else []
    exact = [key for key in queue if key not in organizer_ids and key != OPENLAB_ID]
    organizer = [key for key in queue if key in organizer_ids]
    # Reserve one organizer slot, and check it after CERN and the first exact approval.
    exact = exact[:LEAD_LIMIT - len(cern) - bool(organizer)]
    organizer = organizer[:LEAD_LIMIT - len(cern) - len(exact)]
    return cern + exact[:1] + organizer[:1] + exact[1:] + organizer[1:], queue


def retain_active(record, now, *, html_only=False, drafts_only=False, organizer=False):
    if (drafts_only or (html_only and 'research_evidence' not in record)
            or (organizer and not organizer_location(record.get('application_url')))
            or not _review_stamp(record, now)):
        return False
    try:
        window, _ = application_window_at(record, now)
    except (TypeError, ValueError, OverflowError):
        return False
    return window in ('open', 'rolling', 'forthcoming')


def extractor_argv():
    config = os.environ.get(EXTRACTOR_ENV)
    if config is None:
        return None
    argv = json.loads(config)
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(arg, str) and arg and '\0' not in arg for arg in argv)
            or not os.path.isabs(argv[0]) or not os.path.isfile(argv[0]) or not os.access(argv[0], os.X_OK)):
        raise ValueError(f'set {EXTRACTOR_ENV} to a JSON argv array with an absolute executable')
    return argv


def run(directory, fetch, search, clock, *, no_legacy_text=False, generic_drafts_only=False, deadline=None):
    argv = extractor_argv()
    approvals = read_optional_json(directory / APPROVALS, {})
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
    discovery = load_discovery(directory)
    if discovery is None:
        raise ValueError('save discovery.json first')
    leads = {}
    for lead in discovery['leads']:
        if lead['id'] in leads:
            raise ValueError('duplicate discovery lead ID')
        leads[lead['id']] = lead
    path = directory / GENERATED_FILE
    previous = load_generated_evidence(path)
    records, drafts = [], []
    unavailable = set()
    checked_at = {}
    outcomes = {lead_id: ('held', 'Unapproved: add an exact official URL after review.') for lead_id in leads}
    scopes = organizer_scopes(directory)
    organizer_ids = set()
    for lead_id, lead in leads.items():
        if lead_id in approvals or lead_id == OPENLAB_ID or not stated_intake(lead.get('intake')):
            continue
        matches = matching_postings(lead, scopes)
        if len(matches) > 1:
            outcomes[lead_id] = ('held', 'Multiple allowlisted posting URLs; review the exact intake.')
        elif matches:
            approvals[lead_id] = {'official': matches.pop()}
            organizer_ids.add(lead_id)
    for lead_id, approval in list(approvals.items()):
        openlab = lead_id == OPENLAB_ID or approval['official'] == OPENLAB_URL
        if lead_id not in leads:
            del approvals[lead_id]
        elif openlab and not (lead_id == OPENLAB_ID and approval == {'official': OPENLAB_URL}):
            outcomes[lead_id] = ('held', 'CERN Openlab approval must match the exact lead ID and URL with no fallback.')
            del approvals[lead_id]
        elif not openlab and argv is None:
            outcomes[lead_id] = ('held', f'No extractor configured; set {EXTRACTOR_ENV} to check this lead.')
            del approvals[lead_id]
    order, queue = verification_order(approvals, organizer_ids, previous)
    not_due = [lead_id for lead_id in queue if lead_id not in order]
    confirmed = ('confirmed', 'Official source evidence confirmed; applicant eligibility is checked separately.')
    unsupported = ('held', 'Official evidence changed or unsupported; review the approved page.')
    for lead_id in order:
        approval = approvals[lead_id]
        url = approval['official']
        openlab = lead_id == OPENLAB_ID
        lead_deadline = min(deadline, time.monotonic() + LEAD_SECONDS) if deadline is not None else None
        outcome = unsupported
        draft = record = None
        try:
            with time_limit(lead_deadline):
                checked_at[lead_id] = clock().isoformat()
                text = checked_fetch(fetch, url)
                stamp = clock()
                if openlab:
                    record = openlab_candidate(leads[lead_id], text, stamp)
                elif isinstance(text, str) and text.lstrip('\ufeff \r\n\t').startswith('<'):
                    if checked := html_draft(leads[lead_id], approval, text, stamp, argv, fetch,
                                             None if generic_drafts_only else search, clock):
                        draft, record = checked
                        if (record and not generic_drafts_only
                                and (lead_id not in organizer_ids or organizer_location(record['application_url']))):
                            draft = None
                        else:
                            record = None
                            reason = ('Draft-only mode; automatic promotion disabled.' if generic_drafts_only
                                      else 'HTML draft only; review unsupported or unconfirmed source claims.')
                            outcome = ('draft', reason)
                elif no_legacy_text or generic_drafts_only or lead_id in organizer_ids:
                    outcome = ('held', 'This verification mode does not promote legacy plain text.')
                elif checked := candidate(leads[lead_id], approval, page_lines(text), stamp, fetch, search, clock):
                    record, fallback_text = checked
                    extract([text] if fallback_text is None else [text, fallback_text], argv)
        except DeadlineExpired:
            unavailable.add(lead_id)
            outcomes[lead_id] = (('deferred', 'Weekly verification deadline reached.') if lead_deadline == deadline
                                 else ('held', 'Lead check timed out. Needs review.'))
        except EvidenceUnavailable as exc:
            unavailable.add(lead_id)
            outcomes[lead_id] = ('held', f'{exc} Needs review.')
        else:
            if record is not None:
                records.append(record)
            if draft is not None:
                drafts.append(draft)
            outcomes[lead_id] = confirmed if record is not None else outcome
    now = clock()
    active = previous_records(previous, leads, approvals, ('opportunities',))
    carried = {}
    for lead_id in not_due:
        outcomes[lead_id] = ('deferred', 'Outside the automatic verification limit; queued for another run.')
        organizer = lead_id in organizer_ids
        if lead_id in active and retain_active(active[lead_id], now, html_only=no_legacy_text or organizer,
                                               drafts_only=generic_drafts_only, organizer=organizer):
            carried[lead_id] = active[lead_id]
    snapshots = previous_records(previous, leads, approvals, ('last_verified', 'opportunities'))
    write_private_json(path, {
        'generated_at': now.isoformat(),
        'opportunities': [*records, *carried.values()], 'drafts': drafts,
        'last_verified': [record for key, record in snapshots.items()
                          if key in unavailable or (key in not_due and key not in carried)],
        'check_order': [*(key for key in queue if key not in checked_at), *checked_at],
        'outcomes': [{'id': lead_id, 'status': status, 'reason': reason,
                      **({'checked_at': checked_at[lead_id]} if lead_id in checked_at else {}),
                      **({'retained': True} if lead_id in carried else {})}
                     for lead_id, (status, reason) in outcomes.items()],
    })
    deferred = sum(status == 'deferred' for status, _ in outcomes.values())
    return {'verified': len(records), 'held': len(leads) - len(records) - deferred,
            **({'deferred': deferred} if deferred else {}), **({'retained': len(carried)} if carried else {})}


def main(argv=None, *, deadline=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir')
    parser.add_argument('--replay', type=Path, help='Use only synthetic local page captures')
    parser.add_argument('--now', help='Fixed UTC timestamp (replay only)')
    parser.add_argument('--no-legacy-text', action='store_true', help='Do not promote legacy plain-text pages')
    parser.add_argument('--generic-drafts-only', action='store_true', help='Save generic HTML as drafts only')
    args = parser.parse_args(argv)
    try:
        fetch, clock = fetch_page, lambda: datetime.now(timezone.utc)
        search = None
        if not args.replay and SEARXNG_URL_ENV in os.environ:
            search_endpoint()
            search = search_public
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
        summary = run(_data_dir(args.data_dir), fetch, search, clock,
                      no_legacy_text=args.no_legacy_text, generic_drafts_only=args.generic_drafts_only,
                      deadline=deadline)
    except InvalidGeneratedEvidence:
        print(f'verification failed; {GENERATED_FILE} is unreadable or invalid and was left unchanged.',
              file=sys.stderr)
        return 2
    except (OSError, ValueError, HTTPException, subprocess.SubprocessError, KeyError, TypeError, RecursionError):
        print('verification failed; generated evidence unchanged. '
              'Check approvals, organizer allowlist, saved leads, pages, and extractor.', file=sys.stderr)
        return 2
    print(json.dumps(summary))
    return 0


if __name__ == '__main__':
    sys.exit(main())
