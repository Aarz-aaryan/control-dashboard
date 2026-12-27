from http.client import HTTPResponse, HTTPSConnection
from contextlib import redirect_stderr, redirect_stdout
from html import escape
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from fellowships import load_shortlist
from fellowships_status import attach_status, set_status
from fellowships_verify import fetch_page, main as verify_main


class ApprovedTransport(unittest.TestCase):
    def test_redirect_is_not_followed_even_on_same_host(self):
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(
            b'HTTP/1.1 302 Found\r\nLocation: /other\r\nContent-Length: 0\r\n\r\n')
        response = HTTPResponse(sock)
        response.begin()
        with patch.object(HTTPSConnection, 'request') as request, patch.object(
                HTTPSConnection, 'getresponse', return_value=response):
            with self.assertRaises(HTTPError) as stopped:
                fetch_page('https://organizer.example/approved?q=1')
            stopped.exception.close()
            self.assertEqual(stopped.exception.code, 302)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[:2], ('GET', '/approved?q=1'))

    def test_refresh_header_cannot_supply_evidence(self):
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(
            b'HTTP/1.1 200 OK\r\nRefresh: 0; url=/other\r\nContent-Length: 0\r\n\r\n')
        response = HTTPResponse(sock)
        response.begin()
        with patch.object(HTTPSConnection, 'request') as request, patch.object(
                HTTPSConnection, 'getresponse', return_value=response):
            with self.assertRaises(ValueError):
                fetch_page('https://organizer.example/programs/lab/2027')
            self.assertEqual(request.call_count, 1)

    def test_approved_html_response_reaches_reader(self):
        body = b'<main><h1>Summer Student Programme</h1></main>'
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(
            b'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: '
            + str(len(body)).encode() + b'\r\n\r\n' + body)
        response = HTTPResponse(sock)
        response.begin()
        with patch.object(HTTPSConnection, 'request') as request, patch.object(
                HTTPSConnection, 'getresponse', return_value=response):
            self.assertEqual(fetch_page('https://careers.cern/jobs/summer-2027'), body.decode())
            self.assertEqual(request.call_args.args[:2], ('GET', '/jobs/summer-2027'))

    def test_private_dns_answer_is_rejected_before_connect(self):
        import socket
        answer = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))
        with patch('socket.getaddrinfo', return_value=[answer]), patch('socket.socket') as connect:
            with self.assertRaises(ValueError):
                fetch_page('https://organizer.example/approved')
            connect.assert_not_called()


class WeeklyVerification(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.url = 'https://organizer.example/2027'
        self.put('profile.json', {'citizenship': 'UK'})
        self.put('discovery.json', {'leads': [{
            'id': 'lab--summer-2027', 'program': 'Example Lab',
            'source_urls': ['https://listing.example/lab'],
            'intake': {'season': 'summer', 'year': 2027},
        }]})
        self.approve()
        self.page = ('Program: Example Lab\nOrganisation: Example Institute\nIntake: Summer 2027\n'
                     'Placement: paid research\nApplications: open\nDeadline (UTC): 2027-06-01\n'
                     'Apply: https://organizer.example/apply\nEligibility (complete):\n'
                     'Citizenship: UK, IE\n')
        self.stub = Path(__file__).parent / 'fixtures' / 'fellowships' / 'extract_quotes.py'

    def approve(self, **extras):
        self.put('verification-approvals.json', {'lab--summer-2027': {'official': self.url, **extras}})

    def put(self, name, document):
        (self.directory / name).write_text(json.dumps(document), encoding='utf-8')

    def run_weekly(self, *, mode='all', pages=None, search=None, now='2027-01-01T00:00:00Z', timeout=10, flags=()):
        self.put('replay.json', {'pages': {self.url: self.page} if pages is None else pages,
                                 'search': search or {}})
        env = os.environ.copy()
        env.pop('FELLOWSHIPS_EXTRACTOR_ARGV', None)
        if mode is not None:
            env['FELLOWSHIPS_EXTRACTOR_ARGV'] = json.dumps([sys.executable, str(self.stub.resolve()), mode])
        return subprocess.run([sys.executable, 'fellowships_verify.py', '--data-dir', str(self.directory),
                               '--replay', str(self.directory / 'replay.json'), '--now', now, *flags],
                              env=env,
                              text=True, capture_output=True, timeout=timeout)

    def shortlist(self, day='2027-01-01'):
        from datetime import datetime
        return load_shortlist(self.directory, datetime.fromisoformat(day + 'T00:00:00+00:00'))

    def test_promotes_without_operator_evidence_and_evaluates_profile_locally(self):
        result = self.run_weekly()
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = self.shortlist()['open']
        self.assertEqual(entry['id'], 'lab--summer-2027')
        self.assertEqual(entry['eligibility'][0]['evidence'], {
            'source_url': self.url, 'quote': 'Citizenship: UK, IE', 'retrieved_at': '2027-01-01T00:00:00+00:00',
        })
        self.assertFalse((self.directory / 'reviewed.json').exists())
        self.assertEqual((self.directory / 'generated-evidence.json').stat().st_mode & 0o777, 0o600)
        self.put('profile.json', {'citizenship': 'FR'})
        self.assertEqual(self.shortlist()['counts']['ineligible'], 1)

    def setup_openlab(self, *, seed=True):
        self.url = ('https://jobs.smartrecruiters.com/CERN/'
                    '744000159596524-cern-openlab-summer-student-programme-2027')
        self.openlab_id = 'cern-openlab--summer-2027'
        self.put('verification-approvals.json', {self.openlab_id: {'official': self.url}})
        if seed:
            self.put('discovery.json', {'leads': [{
                'id': self.openlab_id, 'program': 'CERN OPENLAB Summer Student Programme 2027',
                'source_urls': [self.url], 'intake': {'season': 'summer', 'year': 2027},
            }]})
        self.page = (self.stub.parent / 'cern-openlab-2027.html').read_text(encoding='utf-8')
        self.profile = {
            'degree_level': 'bachelor', 'phd_candidate': False, 'cern_openlab_2027_related_degree': True,
            'strong_computing_profile': True, 'cern_openlab_2027_full_time_academic_years': 3,
            'cern_openlab_2027_full_time_throughout': True, 'good_english': True,
            'cern_worked_over_three_months': False, 'cern_previous_summer_student': False,
        }
        self.put('profile.json', self.profile)

    def run_composed_weekly(self, listings, now='2027-01-01', launcher=('fellowships_weekly.py',)):
        return subprocess.run([
            sys.executable, *launcher, '--data-dir', str(self.directory),
            '--discovery-replay', str(listings), '--verification-replay', str(self.directory / 'replay.json'),
            '--now', now + 'T00:00:00Z',
        ], text=True, capture_output=True, timeout=10)

    def setup_organizer_html(self):
        self.page = '''<!doctype html><html><head><title>Example Lab</title></head><body>
        <main><h1>Example Lab</h1><p>Intake: Summer 2027</p>
        <section><h2>About the program</h2><p>This is a paid research internship.</p>
        <p>Analyze research data.</p></section>
        <section><h2>Who can apply</h2><ul>
        <li>Applicants must be citizens of UK or IE.</li>
        <li>Applicants must graduate by 2028.</li></ul></section>
        <section><h2>Applications</h2><p>Applications are open.</p>
        <p>Application deadline (UTC): 2027-02-10</p><a href="/apply/2027">Apply now</a></section>
        </main></body></html>'''
        self.put('profile.json', {'citizenship': 'UK', 'graduation_year': 2028,
                                  'experience': ['research data analysis'], 'unapproved_key': 'private sentinel'})

    def test_weekly_promotes_approved_organizer_html_and_rescores_locally(self):
        self.setup_organizer_html()
        self.put('replay.json', {'pages': {self.url: self.page}})
        argv = json.dumps([sys.executable, str(self.stub.resolve()), 'html-proposal'])
        with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': argv}):
            result = self.run_composed_weekly(self.stub.parent / 'discovery')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['verified'], 1)
        entry, = self.shortlist()['open']
        self.assertTrue(entry['ready_to_apply'])
        self.assertEqual(entry['application_url'], 'https://organizer.example/apply/2027')
        self.assertEqual(entry['deadline'], '2027-02-10')
        self.assertEqual(entry['score'], 10)
        self.assertEqual(entry['eligibility'][1]['evidence']['quote'], 'Applicants must graduate by 2028.')
        record, = json.loads((self.directory / 'generated-evidence.json').read_bytes())['opportunities']
        self.assertEqual(record['experience_evidence']['research data analysis']['quote'], 'Analyze research data.')
        self.assertNotIn('private sentinel', json.dumps(record))
        self.put('profile.json', {'citizenship': 'UK', 'graduation_year': 2028})
        self.assertEqual(self.shortlist()['open'][0]['score'], 1)
        self.put('profile.json', {'citizenship': 'UK'})
        self.assertEqual(self.shortlist()['counts']['unresolved'], 1)
        self.put('profile.json', {'citizenship': 'UK', 'graduation_year': 2029})
        self.assertEqual(self.shortlist()['counts']['ineligible'], 1)

    def test_weekly_discovers_allowlisted_organizer_and_keeps_application_status(self):
        self.setup_organizer_html()
        for name in ('discovery.json', 'verification-approvals.json'):
            (self.directory / name).unlink()
        official = 'https://organizer.example/programs/lab/2027'
        allowlist = 'verification-organizers.json'
        self.put(allowlist, ['https://organizer.example/programs/lab'])
        (self.directory / allowlist).chmod(0o600)
        policy = (self.directory / allowlist).read_bytes()
        page = self.page.replace('<h1>Example Lab</h1>', '<h1>Example Lab Summer 2027</h1>')
        self.put('replay.json', {'pages': {official: page}})
        argv = json.dumps([sys.executable, str(self.stub.resolve()), 'html-proposal-discovered'])
        with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': argv}):
            for now in ('2027-01-01', '2027-01-08'):
                result = self.run_composed_weekly(self.stub.parent / 'discovery-organizers', now)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'verified': 1, 'held': 1})
                saved = json.loads((self.directory / 'generated-evidence.json').read_bytes())
                self.assertEqual({item['id']: item['status'] for item in saved['outcomes']}, {
                    'example-lab--summer-2027': 'confirmed', 'unknown-lab--summer-2027': 'held',
                })
                entry, = attach_status(self.shortlist(now), self.directory)['open']
                self.assertEqual(entry['id'], 'example-lab--summer-2027')
                self.assertTrue(entry['ready_to_apply'])
                self.assertEqual(entry['eligibility'][0]['evidence']['source_url'], official)
                self.assertEqual(entry['paid_evidence']['retrieved_at'], now + 'T00:00:00+00:00')
                if now == '2027-01-01':
                    tracked = set_status(entry['id'], 'applied', self.directory)
                    status = (self.directory / 'status.json').read_bytes()
                else:
                    self.assertEqual(entry['application'], tracked)
                    self.assertEqual((self.directory / 'status.json').read_bytes(), status)
        self.assertFalse((self.directory / 'verification-approvals.json').exists())
        self.assertEqual((self.directory / allowlist).read_bytes(), policy)

    def organizer_feed(self, items):
        listings = self.directory / 'listings'
        listings.mkdir(exist_ok=True)
        rows = ''.join(
            f'<item><title>{title} Summer 2027</title><link>https://opportunitydesk.org/{i}/</link>'
            '<description><![CDATA[' + ''.join(f'<a href="{escape(url)}">Program page</a>' for url in urls)
            + ']]></description></item>' for i, (title, urls) in enumerate(items)
        )
        (listings / 'opportunity_desk.html').write_text(f'<rss><channel>{rows}</channel></rss>', encoding='utf-8')
        return listings

    def test_weekly_does_not_fetch_untrusted_or_ambiguous_organizer_links(self):
        (self.directory / 'verification-approvals.json').unlink()
        self.put('verification-organizers.json', ['https://organizer.example/programs/lab'])
        base = 'https://organizer.example/programs/lab'
        listings = self.organizer_feed([
            ('Lookalike', ['https://organizer.example.other.test/programs/lab/2027']),
            ('Userinfo', ['https://organizer.example@other.test/programs/lab/2027']),
            ('Path sibling', [base + '-hosted/2027']),
            ('Query', [base + '?next=https://unknown.example/']),
            ('Empty query', [base + '?']),
            ('Fragment', [base + '/2027#details']),
            ('Traversal', [base + '/../2027']),
            ('Encoded traversal', [base + '/%2e%2e/2027']),
            ('Repeated separator', [base + '//2027']),
            ('Multiple matches', [base + '/a', base + '/b']),
            ('Aggregator', ['https://opportunitydesk.org/programs/lab/2027']),
        ])
        self.put('replay.json', {'pages': {}})
        with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': json.dumps([sys.executable])}):
            result = self.run_composed_weekly(listings)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 12})  # Includes the retained setup lead.
        self.assertEqual(self.shortlist()['open'], [])

    def test_aggregator_allowlist_prefix_is_invalid_and_keeps_previous_evidence(self):
        self.setup_organizer_html()
        self.assertEqual(self.run_weekly(mode='html-proposal').returncode, 0)
        evidence = self.directory / 'generated-evidence.json'
        saved = evidence.read_bytes()
        self.put('verification-organizers.json', ['https://sub.opportunitydesk.org/programs'])
        result = self.run_weekly(mode='html-proposal')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(evidence.read_bytes(), saved)

    def test_weekly_explicit_approval_wins_and_reserves_a_frontier_slot(self):
        base = 'https://organizer.example/programs/lab'
        explicit_id = 'example-lab--summer-2027'
        explicit_url = 'https://organizer.example/reviewed/2027'
        self.put('verification-organizers.json', [base])
        self.put('verification-approvals.json', {explicit_id: {'official': explicit_url}})
        listings = self.organizer_feed([('Example Lab', [base + '/unreviewed'])] + [
            (f'Program {i}', [f'{base}/{i}']) for i in reversed(range(9))
        ])
        # Missing replay URLs cause the command to fail if it fetches outside the frontier.
        self.put('replay.json', {'pages': {explicit_url: None, **{f'{base}/{i}': None for i in range(7)}}})
        with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': json.dumps([sys.executable])}):
            result = self.run_composed_weekly(listings)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 9, 'deferred': 2})
        outcomes = json.loads((self.directory / 'generated-evidence.json').read_bytes())['outcomes']
        self.assertEqual({item['id'] for item in outcomes if 'limit' in item['reason']}, {
            'program-7--summer-2027', 'program-8--summer-2027',
        })

    def test_weekly_full_exact_frontier_still_checks_trusted_organizers(self):
        self.setup_openlab()
        base = 'https://organizer.example/programs/lab'
        exact = [(f'Exact {i}', f'{base}/exact/{i}') for i in range(7)]
        listings = self.organizer_feed([*[(name, [url]) for name, url in exact],
                                        ('Trusted One', [base + '/trusted'])])
        self.put('verification-organizers.json', [base])
        self.put('verification-approvals.json', {self.openlab_id: {'official': self.url}, **{
            f'exact-{i}--summer-2027': {'official': url} for i, (_, url) in enumerate(exact)}})
        self.put('replay.json', {'pages': {self.url: self.page, base + '/trusted': None,
                                           **{url: None for _, url in exact}}})
        checked = set()
        for day in ('2027-01-01', '2027-01-08'):
            with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': json.dumps([sys.executable])}):
                result = self.run_composed_weekly(listings, day)
            self.assertEqual(result.returncode, 0, result.stderr)
            outcomes = json.loads((self.directory / 'generated-evidence.json').read_bytes())['outcomes']
            current = {item['id'] for item in outcomes if 'checked_at' in item}
            self.assertEqual(len(current), 8)
            self.assertTrue({self.openlab_id, 'trusted-one--summer-2027'} <= current)
            checked |= current
        self.assertEqual(len(checked), 9)

    def test_weekly_rotates_to_ninth_organizer_and_keeps_only_fresh_not_due_records(self):
        self.setup_organizer_html()
        (self.directory / 'verification-approvals.json').unlink()
        base = 'https://organizer.example/programs/lab'
        official = base + '/ninth'
        lead_id = 'example-lab--summer-2027'
        self.put('verification-organizers.json', [base])
        others = [(f'Alpha {i}', f'{base}/a{i}') for i in range(8)] + [
            (f'Zulu {i}', f'{base}/z{i}') for i in range(7)]
        listings = self.organizer_feed([(name, [url]) for name, url in [*others, ('Example Lab', official)]])
        page = self.page.replace('<h1>Example Lab</h1>', '<h1>Example Lab Summer 2027</h1>')
        pages = {official: page, **{url: None for _, url in others}}
        path = self.directory / 'generated-evidence.json'
        argv = [sys.executable, str(self.stub.resolve()), 'html-proposal-discovered']

        def run(day, *, config=argv):
            with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': json.dumps(config)}):
                result = self.run_composed_weekly(listings, day)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(path.read_bytes())
            outcome = next(item for item in output['outcomes'] if item['id'] == lead_id)
            return output, outcome

        self.put('replay.json', {'pages': pages})
        first, outcome = run('2027-01-01')
        self.assertEqual(outcome['status'], 'deferred')
        self.assertEqual(first['opportunities'], [])
        second, outcome = run('2027-01-08')
        self.assertEqual(outcome['status'], 'confirmed')
        prior, = second['opportunities']
        third, outcome = run('2027-01-15')
        self.assertEqual(outcome['status'], 'deferred')
        self.assertEqual(third['opportunities'], [prior])
        self.assertEqual(self.shortlist('2027-01-15')['open'][0]['reviewed_at'], '2027-01-08T00:00:00+00:00')

        fourth, outcome = run('2027-01-22', config=[sys.executable, '-c',
                                                     'import sys; sys.stdin.read(); print("{")'])
        self.assertEqual(outcome['status'], 'held')
        self.assertEqual(fourth['last_verified'], [prior])
        self.assertEqual(fourth['opportunities'], [])
        fifth, outcome = run('2027-01-29')
        self.assertEqual(outcome['status'], 'deferred')
        self.assertEqual(fifth['opportunities'], [])  # Never reactivate the last_verified snapshot.

        for day, deadline in (('2027-02-08', prior['deadline']), ('2027-01-16', '2027-01-15')):
            with self.subTest(day=day, deadline=deadline):
                self.put('generated-evidence.json', {**second, 'opportunities': [{**prior, 'deadline': deadline}]})
                output, outcome = run(day)
                self.assertEqual(outcome['status'], 'deferred')
                self.assertEqual(output['opportunities'], [])

    def test_weekly_deadline_saves_completed_checks_and_defers_due_leads(self):
        self.setup_openlab()
        cern = self.url
        base = 'https://organizer.example/programs/lab'
        explicit = 'slow-lab--summer-2027'
        self.put('verification-approvals.json', {explicit: {'official': base + '/slow'},
                                                  self.openlab_id: {'official': cern}})
        self.put('verification-organizers.json', [base])
        listings = self.organizer_feed([('Slow Lab', [base + '/slow']), ('Other Lab', [base + '/other'])])
        self.put('replay.json', {'pages': {cern: self.page, base + '/slow':
                                           '<main><h1>Slow Lab Summer 2027</h1></main>', base + '/other': None}})
        argv = json.dumps([sys.executable, '-c', 'import sys,time; sys.stdin.read(); time.sleep(30)'])
        launcher = ('-c', 'import fellowships_weekly as w; w.WEEKLY_SECONDS = 0.75; '
                          'raise SystemExit(w.main())')
        with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': argv}):
            result = self.run_composed_weekly(listings, launcher=launcher)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads((self.directory / 'generated-evidence.json').read_bytes())
        self.assertEqual([item['id'] for item in self.shortlist()['open']], [self.openlab_id])
        self.assertEqual({item['id']: item['status'] for item in output['outcomes']}, {
            self.openlab_id: 'confirmed', explicit: 'deferred', 'other-lab--summer-2027': 'deferred',
        })

    def test_weekly_allowlist_holds_html_redirects_and_incomplete_evidence(self):
        self.setup_organizer_html()
        for name in ('discovery.json', 'verification-approvals.json'):
            (self.directory / name).unlink()
        base = 'https://organizer.example/programs/lab'
        official = base + '/2027'
        listings = self.organizer_feed([('Example Lab', [official])])
        page = self.page.replace('<h1>Example Lab</h1>', '<h1>Example Lab Summer 2027</h1>')
        argv = json.dumps([sys.executable, str(self.stub.resolve()), 'html-proposal-discovered'])
        self.put('replay.json', {'pages': {}})
        with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': argv}):
            result = self.run_composed_weekly(listings)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
            self.put('verification-organizers.json', [base])
            for old, new in (
                ('</head>', '<meta http-equiv="refresh" content="0; url=/other"></head>'),
                ('</ul>', '<li>Work authorization is required.</li></ul>'),
                ('/apply/2027', '/apply/2027?next=https://unknown.example/'),
                ('Applicants must be citizens of UK or IE.', 'Citizenship: see authoritative guidance'),
            ):
                with self.subTest(new=new):
                    self.put('replay.json', {'pages': {official: page.replace(old, new, 1)}})
                    result = self.run_composed_weekly(listings)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
                    self.assertEqual(self.shortlist()['open'], [])

    def setup_html_referral(self):
        self.setup_organizer_html()
        self.fallback = 'https://agency.example/2027/lab'
        self.approve(fallback=[self.fallback])
        self.referral = 'Citizenship: see authoritative guidance'
        self.rule = 'Applicants must be citizens of UK.'
        self.page = self.page.replace('Applicants must be citizens of UK or IE.', self.referral)
        self.guidance = ('<main><h1>Example Lab</h1><p>Intake: Summer 2027</p>'
                         f'<h2>Eligibility</h2><p>{self.rule}</p></main>')

    def test_weekly_confirms_one_authoritative_html_rule_and_checks_the_profile_locally(self):
        self.setup_html_referral()
        self.put('replay.json', {'pages': {self.url: self.page, self.fallback: self.guidance}, 'search': {
            'eligibility citizenship': [self.fallback + '?other=1', 'https://unapproved.example/', self.fallback],
        }})
        self.put('status.json', {'operator state': 'untouched'})
        self.put('reviewed.json', {'opportunities': []})
        protected = ('status.json', 'reviewed.json', 'profile.json', 'verification-approvals.json', 'replay.json')
        before = {name: (self.directory / name).read_bytes() for name in protected}
        argv = json.dumps([sys.executable, str(self.stub.resolve()), 'html-proposal'])
        with patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': argv,
                                     'FELLOWSHIPS_SEARXNG_URL': 'http://127.0.0.1:1/no-replay-network'}):
            result = self.run_composed_weekly(self.stub.parent / 'discovery')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['verified'], 1)
        entry, = self.shortlist()['open']
        self.assertTrue(entry['ready_to_apply'])
        self.assertEqual(entry['eligibility'][0]['evidence'], {
            'source_url': self.fallback, 'quote': self.rule, 'method': 'targeted_web',
            'retrieved_at': '2027-01-01T00:00:00+00:00',
        })
        self.assertEqual(entry['eligibility'][1]['evidence']['source_url'], self.url)
        record, = json.loads((self.directory / 'generated-evidence.json').read_bytes())['opportunities']
        self.assertEqual(record['requirements'][0]['referral_evidence']['quote'], self.referral)
        self.assertEqual({name: (self.directory / name).read_bytes() for name in protected}, before)
        self.put('profile.json', {'citizenship': 'IE', 'graduation_year': 2028})
        self.assertEqual(self.shortlist()['counts']['ineligible'], 1)

    def test_html_referral_can_resolve_graduation_year(self):
        self.setup_html_referral()
        self.setup_organizer_html()
        posting = self.page.replace('Applicants must graduate by 2028.', 'Graduation year: see authoritative guidance')
        guidance = self.guidance.replace(self.rule, 'Applicants must graduate by 2027.')
        self.put('profile.json', {'citizenship': 'UK', 'graduation_year': 2027})
        result = self.run_weekly(mode='html-proposal', flags=['--no-legacy-text'],
                                 pages={self.url: posting, self.fallback: guidance},
                                 search={'eligibility graduation year': [self.fallback]})
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = self.shortlist()['open']
        self.assertEqual(entry['eligibility'][1]['evidence']['source_url'], self.fallback)
        self.put('profile.json', {'citizenship': 'UK', 'graduation_year': 2028})
        self.assertEqual(self.shortlist()['counts']['ineligible'], 1)

    def test_html_referral_can_resolve_current_enrollment(self):
        self.setup_html_referral()
        self.setup_organizer_html()
        posting = self.page.replace('Applicants must graduate by 2028.', 'Enrollment: see authoritative guidance')
        guidance = self.guidance.replace(self.rule, 'Applicants must be currently enrolled students.')
        self.put('profile.json', {'citizenship': 'UK', 'currently_enrolled': True})
        result = self.run_weekly(mode='html-proposal', flags=['--no-legacy-text'],
                                 pages={self.url: posting, self.fallback: guidance},
                                 search={'eligibility enrollment': [self.fallback]})
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = self.shortlist()['open']
        self.assertEqual(entry['eligibility'][1]['evidence']['source_url'], self.fallback)
        self.put('profile.json', {'citizenship': 'UK', 'currently_enrolled': False})
        self.assertEqual(self.shortlist()['counts']['ineligible'], 1)

    def test_html_referral_holds_when_the_source_is_absent_ambiguous_or_conflicting(self):
        self.setup_html_referral()
        other = 'https://agency.example/2027/other'
        self.approve(fallback=[self.fallback, other])
        for name, urls, body in (
            ('no results', [], None),
            ('unapproved path', [self.fallback + '/other'], None),
            ('ambiguous approved results', [self.fallback, other], None),
            ('no usable HTML body', [self.fallback], None),
            ('wrong intake', [self.fallback], self.guidance.replace('Summer 2027', 'Summer 2028')),
            ('wrong program', [self.fallback], self.guidance.replace('Example Lab', 'Other Lab')),
            ('wrong field', [self.fallback], self.guidance.replace(self.rule, 'Applicants must graduate by 2028.')),
            ('unsupported rule', [self.fallback], self.guidance.replace(self.rule, 'Only UK residents can apply.')),
            ('conflicting rules', [self.fallback], self.guidance.replace('</main>', '<p>Citizenship: FR</p></main>')),
            ('hidden exception', [self.fallback], self.guidance.replace('</main>', '<aside>Except UK.</aside></main>')),
        ):
            with self.subTest(name=name):
                pages = {self.url: self.page}
                if urls == [self.fallback]:
                    pages[self.fallback] = body
                result = self.run_weekly(mode='html-proposal', pages=pages, search={'eligibility citizenship': urls})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
                self.assertEqual(self.shortlist()['open'], [])

    def test_html_referral_does_not_search_without_one_supported_gap(self):
        self.setup_html_referral()
        for posted, mode, flags in (
            (self.page.replace('Applicants must graduate by 2028.', 'Graduation year: see authoritative guidance'),
             'html-proposal', ()),
            (self.page.replace('</ul>', '<li>Citizenship: FR</li></ul>'), 'html-proposal', ()),
            (self.page, 'html-proposal-omit', ()),
            (self.page, 'html-proposal', ('--generic-drafts-only',)),
        ):
            with self.subTest(mode=mode, flags=flags, page=posted):
                result = self.run_weekly(mode=mode, pages={self.url: posted}, flags=flags,
                                         search={'eligibility citizenship': [self.fallback]})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.shortlist()['open'], [])

    def test_search_uses_only_public_terms_and_never_treats_snippets_as_evidence(self):
        self.setup_html_referral()
        argv = json.dumps([sys.executable, str(self.stub.resolve()), 'html-proposal'])
        search = Mock()
        search.open.return_value = io.BytesIO(json.dumps({'results': [
            {'url': self.fallback + '?other=1', 'content': self.rule},
            {'url': self.fallback, 'content': self.rule},
        ]}).encode())
        pages = {self.url: self.page, self.fallback: self.guidance.replace(self.rule, 'Only UK residents can apply.')}
        fetch = Mock(side_effect=pages.__getitem__)
        with (patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': argv,
                                     'FELLOWSHIPS_SEARXNG_URL': 'http://search.example/search'}),
              patch('fellowships_verify.fetch_page', fetch),
              patch('fellowships_research.build_opener', return_value=search), redirect_stdout(io.StringIO())):
            self.assertEqual(verify_main(['--data-dir', str(self.directory), '--no-legacy-text']), 0)
        search.open.assert_called_once()
        self.assertEqual(parse_qs(urlsplit(search.open.call_args.args[0].full_url).query), {
            'q': ['"Example Lab Summer 2027" eligibility citizenship'], 'format': ['json'],
        })
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [self.url, self.fallback])
        output = json.loads((self.directory / 'generated-evidence.json').read_bytes())
        self.assertEqual(output['opportunities'], [])
        self.assertEqual(self.shortlist()['open'], [])

    def test_external_failure_preserves_last_verified_evidence_without_blocking_openlab(self):
        self.setup_html_referral()
        official, posting = self.url, self.page
        result = self.run_weekly(mode='html-proposal', pages={official: posting, self.fallback: self.guidance},
                                 search={'eligibility citizenship': [self.fallback]})
        self.assertEqual(result.returncode, 0, result.stderr)
        generated = self.directory / 'generated-evidence.json'
        previous, = json.loads(generated.read_bytes())['opportunities']
        discovery = json.loads((self.directory / 'discovery.json').read_bytes())
        self.setup_openlab()
        discovery['leads'] += json.loads((self.directory / 'discovery.json').read_bytes())['leads']
        self.put('discovery.json', discovery)
        self.put('verification-approvals.json', {
            previous['id']: {'official': official, 'fallback': [self.fallback]},
            self.openlab_id: {'official': self.url},
        })
        argv = json.dumps([sys.executable, str(self.stub.resolve()), 'html-proposal'])
        for failure in ('no results', 'search timeout', 'degraded search', 'fallback timeout', 'official timeout'):
            with self.subTest(failure=failure):
                def fetch(url):
                    if ((url == self.fallback and failure == 'fallback timeout')
                            or (url == official and failure == 'official timeout')):
                        raise TimeoutError('unavailable')
                    return {official: posting, self.url: self.page}[url]

                search_result = ([], False) if failure == 'no results' else (
                    [self.fallback], failure == 'degraded search')
                search = Mock(return_value=search_result,
                              side_effect=TimeoutError('unavailable') if failure == 'search timeout' else None)
                with (patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': argv,
                                             'FELLOWSHIPS_SEARXNG_URL': 'http://search.example/search'}),
                      patch('fellowships_verify.fetch_page', side_effect=fetch) as transport,
                      patch('fellowships_verify.search_public', search), redirect_stdout(io.StringIO())):
                    self.assertEqual(verify_main(['--data-dir', str(self.directory), '--no-legacy-text']), 0)
                self.assertIn(self.url, [call.args[0] for call in transport.call_args_list])
                output = json.loads(generated.read_bytes())
                self.assertEqual(output['last_verified'], [previous])
                outcome = next(item for item in output['outcomes'] if item['id'] == previous['id'])
                self.assertEqual(outcome['status'], 'held')
                self.assertIn('Needs review', outcome['reason'])
                self.assertEqual([record['id'] for record in output['opportunities']], [self.openlab_id])
                self.assertEqual([item['id'] for item in self.shortlist()['open']], [self.openlab_id])

    def test_operators_can_keep_supported_html_in_draft_only_mode(self):
        self.setup_organizer_html()
        result = self.run_weekly(mode='html-proposal', flags=['--generic-drafts-only'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
        self.assertEqual(self.shortlist()['open'], [])
        output = json.loads((self.directory / 'generated-evidence.json').read_bytes())
        self.assertEqual(output['outcomes'][0]['status'], 'draft')

    def test_html_with_separate_funding_and_research_supports_later_rolling_intake(self):
        self.put('discovery.json', {'leads': [{
            'id': 'coastal--autumn-2028', 'program': 'Coastal Field Fellows',
            'source_urls': ['https://listing.example/coastal'],
            'intake': {'season': 'autumn', 'year': 2028},
        }]})
        self.put('verification-approvals.json', {'coastal--autumn-2028': {'official': self.url}})
        self.put('profile.json', {'currently_enrolled': True, 'experience': ['laboratory experiments']})
        page = '''<main><h1>Coastal Field Fellows</h1><p>Autumn 2028</p>
        <h2>Eligibility criteria</h2><p>Applicants of all nationalities are welcome.</p>
        <p>Applicants must be currently enrolled students.</p>
        <h2>Research work</h2><ol><li>Conduct <strong>laboratory experiments</strong>.</li></ol>
        <h2>Funding</h2><p>Participants receive a stipend.</p>
        <h2>How to apply</h2><p>Applications are accepted on a rolling basis.</p>
        <p>There is no application deadline.</p><p><a href="/coastal/apply">Apply</a></p></main>'''
        result = self.run_weekly(pages={self.url: page}, mode='html-coastal')
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = self.shortlist()['later']
        self.assertIsNone(entry['deadline'])
        self.assertEqual(entry['application_window'], 'rolling')
        self.assertEqual(entry['paid_evidence']['quote'], 'Participants receive a stipend.')
        tracked = set_status(entry['id'], 'applied', self.directory)
        record, = json.loads((self.directory / 'generated-evidence.json').read_bytes())['opportunities']
        self.assertEqual(record['research_evidence']['quote'], 'Conduct laboratory experiments.')
        self.put('reviewed.json', {'opportunities': [{**record, 'application_window': 'closed'}]})
        result = self.run_weekly(pages={self.url: page}, mode='html-coastal')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.shortlist()['later'], [])
        closed, = attach_status(self.shortlist(), self.directory)['closed']
        self.assertFalse(closed['ready_to_apply'])
        self.assertEqual(closed['application'], tracked)

    def test_html_promotion_holds_uncovered_or_contradictory_page_content(self):
        self.setup_organizer_html()
        self.assertEqual(self.run_weekly(mode='html-proposal').returncode, 0)
        self.assertEqual(len(self.shortlist()['open']), 1)
        for name, old, new in (
            ('uncovered rule', '</ul>', '<li>Applicants must be at least 21.</li></ul>'),
            ('outside section', '</main>', '<p>Only doctoral students may apply.</p></main>'),
            ('outside main', '</main>', '</main><p>Only doctoral students may apply.</p>'),
            ('conflicting window', '</main>', '<p>Applications are closed.</p></main>'),
            ('conditional paid', '</main>', '<p>Some candidates will not receive pay.</p></main>'),
            ('hidden rule', '</ul>', '<li hidden>Applicants must be at least 21.</li></ul>'),
            ('dropped sidebar', '</main>', '<aside>Applicants from the UK are not eligible.</aside></main>'),
            ('split negation', '<p>This is', '<div>It is not true that<p>This is'),
            ('wrong year', '</main>', '<p>Intake: Summer 2028</p></main>'),
            ('unsupported exception', '</ul>', '<li>Unless otherwise stated in our FAQ.</li></ul>'),
            ('malformed list', '</li>', ''),
        ):
            with self.subTest(name=name):
                result = self.run_weekly(mode='html-proposal', pages={self.url: self.page.replace(old, new, 1)})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
                self.assertEqual(self.shortlist()['open'], [])

    def test_html_cannot_promote_negated_or_mistranslated_exact_quotes(self):
        self.setup_organizer_html()
        for page, mode in (
            (self.page.replace('This is a paid research internship.', 'This is not a paid research internship.'),
             'html-proposal'),
            (self.page.replace('Applications are open.', 'Applications are not open.'), 'html-proposal'),
            (self.page.replace('Applicants must be citizens of', 'Applicants must not be citizens of'),
             'html-proposal'),
            (self.page, 'html-proposal-omit'),
            (self.page, 'html-proposal-reinterpret'),
            (self.page, 'html-proposal-private-key'),
        ):
            with self.subTest(mode=mode, page=page):
                result = self.run_weekly(mode=mode, pages={self.url: page})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
                self.assertEqual(self.shortlist()['open'], [])

    def test_weekly_seeds_approved_openlab_then_reverifies_during_aggregator_outage(self):
        self.directory = self.directory / 'fresh'
        self.directory.mkdir()
        self.setup_openlab(seed=False)
        self.put('profile.json', {**self.profile, 'experience': ['computing projects']})
        self.put('replay.json', {'pages': {self.url: self.page}})
        outage = self.directory / 'no-aggregators'
        outage.mkdir()
        self.assertFalse((self.directory / 'discovery.json').exists())
        self.assertEqual(self.shortlist()['open'], [])

        for listings, code, now in ((self.stub.parent / 'discovery', 0, '2026-12-30'),
                                     (outage, 1, '2027-01-01')):
            result = self.run_composed_weekly(listings, now)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(json.loads(result.stdout)['verified'], 1)
            discovery = json.loads((self.directory / 'discovery.json').read_bytes())
            lead, = [item for item in discovery['leads'] if item['id'] == self.openlab_id]
            self.assertEqual(lead['source_urls'], [self.url])
            self.assertEqual(discovery['status'] == 'failed', bool(code))
            entry, = attach_status(self.shortlist(), self.directory)['open']
            self.assertEqual(entry['id'], self.openlab_id)
            self.assertTrue(entry['ready_to_apply'])
            self.assertEqual(entry['application_url'], self.url)
            self.assertEqual(entry['eligibility'][0]['evidence']['source_url'], self.url)
            self.assertEqual(entry['paid_evidence']['retrieved_at'], now + 'T00:00:00+00:00')
            self.assertIn('Matched 1 of 2', entry['score_explanation'])
            if not code:
                tracked = set_status(self.openlab_id, 'applied', self.directory)
            else:
                self.assertEqual(entry['application'], tracked)
                self.put('profile.json', {**self.profile, 'phd_candidate': True})
                self.assertEqual(self.shortlist()['counts']['ineligible'], 1)

    def test_weekly_does_not_seed_openlab_from_any_other_url(self):
        self.directory = self.directory / 'fresh'
        self.directory.mkdir()
        self.put('verification-approvals.json', {
            'cern-openlab--summer-2027': {'official': 'https://jobs.smartrecruiters.com/CERN/other'},
        })
        self.put('replay.json', {'pages': {}})
        result = self.run_composed_weekly(self.stub.parent / 'discovery')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['verified'], 0)
        discovery = json.loads((self.directory / 'discovery.json').read_bytes())
        self.assertNotIn('cern-openlab--summer-2027', {lead['id'] for lead in discovery['leads']})
        self.assertEqual(self.shortlist()['open'], [])

    def test_exact_openlab_html_promotes_with_local_facts_and_no_extractor(self):
        self.setup_openlab()
        result = self.run_weekly(mode=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = self.shortlist()['open']
        self.assertEqual(entry['id'], 'cern-openlab--summer-2027')
        self.assertEqual(entry['application_url'], self.url)
        self.assertTrue(entry['ready_to_apply'])
        self.assertEqual(entry['deadline'], '2027-01-21')
        self.assertEqual(entry['deadline_timezone'], 'Europe/Zurich')
        self.assertEqual(entry['paid_evidence']['quote'],
                         'A 94 CHF per calendar day (tax free) subsistence allowance.')
        record, = json.loads((self.directory / 'generated-evidence.json').read_bytes())['opportunities']
        self.assertEqual(record['research_evidence']['quote'],
                         'Contribute to a technical or scientific project within a computing team at CERN.')
        self.assertEqual(record['deadline_evidence']['quote'],
                         'Application Deadline: 21/01/27 at 23:59 (Geneva time)')
        self.assertEqual(len(record['eligibility_evidence']), 5)
        self.assertEqual(record['eligibility_evidence'][2]['quote'], 'You have a good knowledge of English.')
        self.assertTrue(any('all nationalities' in item['evidence']['quote'] for item in entry['eligibility']))
        rule, = [item for item in entry['eligibility'] if item['label'] == 'Not a PhD candidate']
        self.assertIn('(not a PhD candidate)', rule['evidence']['quote'])

    def test_openlab_schedule_and_fit_are_separate_from_confirmed_date_conflicts(self):
        self.setup_openlab()
        self.assertEqual(self.run_weekly(mode=None).returncode, 0)
        profile = {**self.profile, 'experience': ['computing projects']}
        for conflict, ready in ((None, True), ('private detail', True), (True, False)):
            with self.subTest(conflict=conflict):
                self.put('profile.json', {**profile, 'confirmed_date_conflicts': {self.openlab_id: conflict}})
                entry, = self.shortlist()['open']
                self.assertEqual(entry['ready_to_apply'], ready)
                self.assertEqual(entry['date_conflict'], None if ready else 'Confirmed applicant schedule conflict.')
                self.assertIsNone(entry['start_date'])
                self.assertIsNone(entry['end_date'])
                self.assertEqual(entry['placement_schedule']['ideal_start_date'], '2027-06-21')
                self.assertEqual(entry['placement_schedule']['duration_months'], 2)
                self.assertEqual(entry['placement_schedule']['ideal_start_evidence']['quote'], 'Ideal Start Date: 21/6/27')
                self.assertIn('Matched 1 of 2', entry['score_explanation'])
                self.assertNotIn('private detail', json.dumps(entry))
        record, = json.loads((self.directory / 'generated-evidence.json').read_bytes())['opportunities']
        self.assertEqual(record['experience_evidence']['computing projects']['quote'], record['research_evidence']['quote'])
        self.assertNotIn('date_conflict', record)

    def test_missing_optional_extractor_holds_generic_lead_without_suppressing_openlab(self):
        generic_url = self.url
        discovery = json.loads((self.directory / 'discovery.json').read_bytes())
        self.setup_openlab()
        openlab = json.loads((self.directory / 'discovery.json').read_bytes())
        discovery['leads'].extend(openlab['leads'])
        self.put('discovery.json', discovery)
        self.put('verification-approvals.json', {
            'lab--summer-2027': {'official': generic_url}, self.openlab_id: {'official': self.url},
        })
        self.put('profile.json', {'private_sentinel': 'never print this'})
        result = self.run_weekly(mode=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'verified': 1, 'held': 1})
        output = (self.directory / 'generated-evidence.json').read_text()
        self.assertNotIn('private_sentinel', output + result.stdout + result.stderr)
        outcomes = {item['id']: item for item in json.loads(output)['outcomes']}
        self.assertEqual(outcomes[self.openlab_id]['status'], 'confirmed')
        self.assertEqual(outcomes['lab--summer-2027']['status'], 'held')
        self.assertIn('FELLOWSHIPS_EXTRACTOR_ARGV', outcomes['lab--summer-2027']['reason'])

    def test_openlab_holds_missing_or_changed_rules_and_removes_previous_record(self):
        self.setup_openlab()
        english = '<li>You have a good knowledge of English.</li>'
        field = '<li>You are currently pursuing a degree in IT, Computer Science or related field.</li>'
        for original, changed in (
            (english, ''), (english, english + '<li>You must be at least 21.</li>'),
            (english, '<li>You have a good knowledge of English and French.</li>'),
            (field, field + '<li>You must have prior industry experience.</li>'),
            ('21/01/27', '22/01/27'), ('94', '95'),
        ):
            with self.subTest(changed=changed):
                result = self.run_weekly(mode=None)
                self.assertEqual(json.loads(result.stdout), {'verified': 1, 'held': 0})
                result = self.run_weekly(mode=None, pages={self.url: self.page.replace(original, changed, 1)})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
                self.assertEqual(self.shortlist()['open'], [])
                outcome, = json.loads((self.directory / 'generated-evidence.json').read_bytes())['outcomes']
                self.assertEqual(outcome['status'], 'held')
                self.assertIn('changed or unsupported', outcome['reason'])

    def test_openlab_requires_the_exact_approval(self):
        self.setup_openlab()
        for approvals in ({}, {self.openlab_id: {'official': self.url + '?alternate=1'}}):
            self.put('verification-approvals.json', approvals)
            result = self.run_weekly(mode=None, pages={})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
            outcome, = json.loads((self.directory / 'generated-evidence.json').read_bytes())['outcomes']
            self.assertEqual(outcome['status'], 'held')
            self.assertIn('approval' if approvals else 'Unapproved', outcome['reason'])

    def test_openlab_distinguishes_missing_mismatched_and_known_profile_values(self):
        self.setup_openlab()
        result = self.run_weekly(mode=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        for field, mismatch in (
            ('degree_level', 'phd'), ('phd_candidate', True), ('cern_openlab_2027_related_degree', False),
            ('strong_computing_profile', False), ('cern_openlab_2027_full_time_academic_years', 2),
            ('cern_openlab_2027_full_time_throughout', False), ('good_english', False),
            ('cern_worked_over_three_months', True), ('cern_previous_summer_student', True),
        ):
            with self.subTest(field=field):
                self.put('profile.json', {key: value for key, value in self.profile.items() if key != field})
                self.assertEqual(self.shortlist()['counts']['unresolved'], 1)
                self.put('profile.json', {**self.profile, field: mismatch})
                self.assertEqual(self.shortlist()['counts']['ineligible'], 1)
        for field, invalid in (('cern_previous_summer_student', 0), ('phd_candidate', 0),
                               ('cern_openlab_2027_full_time_academic_years', '3')):
            self.put('profile.json', {**self.profile, field: invalid})
            self.assertEqual(self.shortlist()['counts']['unresolved'], 1)

    def test_previous_openlab_evidence_without_candidacy_rule_requires_refresh(self):
        self.setup_openlab()
        self.assertEqual(self.run_weekly(mode=None).returncode, 0)
        output = json.loads((self.directory / 'generated-evidence.json').read_bytes())
        record, = output['opportunities']
        record['requirements'] = [rule for rule in record['requirements'] if rule['field'] != 'phd_candidate']
        self.put('generated-evidence.json', {'opportunities': [record], 'drafts': []})
        self.assertEqual(self.shortlist()['counts']['unresolved'], 1)

    def test_openlab_closes_at_the_geneva_cutoff(self):
        from datetime import datetime
        self.setup_openlab()
        result = self.run_weekly(mode=None, now='2027-01-21T22:58:59Z')
        self.assertEqual(result.returncode, 0, result.stderr)
        for second, bucket in (('22:58:59', 'open'), ('22:59:00', 'closed')):
            now = datetime.fromisoformat(f'2027-01-21T{second}+00:00')
            self.assertEqual(load_shortlist(self.directory, now)['counts'][bucket], 1)

    def test_cern_layout_saves_grounded_draft_outside_shortlist(self):
        page = (self.stub.parent / 'cern-layout.html').read_text()
        self.url = 'https://careers.cern/jobs/summer-2027'
        self.approve()
        self.put('discovery.json', {'leads': [{
            'id': 'lab--summer-2027', 'program': 'CERN Summer Student Programme',
            'source_urls': ['https://listing.example/lab'],
            'intake': {'season': 'summer', 'year': 2027},
        }]})
        result = self.run_weekly(pages={self.url: page}, mode='html')
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads((self.directory / 'generated-evidence.json').read_bytes())
        self.assertEqual(output['opportunities'], [])
        draft, = output['drafts']
        self.assertEqual(draft['status'], 'unverified')
        outcome, = output['outcomes']
        self.assertEqual(outcome['status'], 'draft')
        self.assertIn('review', outcome['reason'])
        self.assertEqual(draft['evidence']['application']['url'], 'https://careers.cern/jobs/summer-2027/apply')
        self.assertEqual(draft['evidence']['eligibility'][1]['quote'],
                         'You have completed at least six semesters of full-time studies.')
        self.assertEqual(self.shortlist()['open'], [])
        external = page.replace('/jobs/summer-2027/apply', 'https://external.example/apply')
        for mode, unresolved in [('html-omit', page), ('html', external)]:
            with self.subTest(mode=mode):
                result = self.run_weekly(pages={self.url: unresolved}, mode=mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads((self.directory / 'generated-evidence.json').read_bytes())['drafts'], [])
                self.assertEqual(self.shortlist()['open'], [])

    def test_extractor_failures_hold_only_the_lead_without_refreshing_old_evidence(self):
        other_id = 'other--summer-2027'
        other_url = 'https://organizer.example/other'
        discovery = json.loads((self.directory / 'discovery.json').read_bytes())
        discovery['leads'].append({**discovery['leads'][0], 'id': other_id, 'program': 'Other Lab'})
        self.put('discovery.json', discovery)
        self.put('verification-approvals.json', {
            'lab--summer-2027': {'official': self.url}, other_id: {'official': other_url},
        })
        pages = {self.url: self.page, other_url: self.page.replace('Example Lab', 'Other Lab')}
        self.assertEqual(self.run_weekly(pages=pages).returncode, 0)
        path = self.directory / 'generated-evidence.json'
        previous = json.loads(path.read_bytes())['opportunities'][0]
        for mode in ('invalid-json', 'overflow', 'timeout'):
            with self.subTest(mode=mode):
                argv = json.dumps([sys.executable, str(self.stub.resolve()), mode])
                self.put('replay.json', {'pages': pages})
                result = subprocess.run([sys.executable, '-c',
                    'import fellowships_verify as v; v.EXTRACTOR_TIMEOUT = 0.5; raise SystemExit(v.main())',
                    '--data-dir', str(self.directory), '--replay', str(self.directory / 'replay.json'),
                    '--now', '2027-01-08T00:00:00Z'], env={**os.environ, 'FELLOWSHIPS_EXTRACTOR_ARGV': argv},
                    text=True, capture_output=True, timeout=4)
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(path.read_bytes())
                self.assertEqual(output['last_verified'], [previous])
                self.assertEqual([record['id'] for record in output['opportunities']], [other_id])
                self.assertEqual([item['id'] for item in self.shortlist('2027-01-08')['open']], [other_id])
                self.assertEqual(output['outcomes'][0]['status'], 'held')

    def test_omitted_quote_does_not_promote_or_refresh_previous_evidence(self):
        path = self.directory / 'generated-evidence.json'
        self.assertEqual(self.run_weekly().returncode, 0)
        prior, = json.loads(path.read_bytes())['opportunities']
        self.assertEqual(self.run_weekly(mode='omit').returncode, 0)
        output = json.loads(path.read_bytes())
        self.assertEqual(output['last_verified'], [prior])
        self.assertEqual(output['opportunities'], [])
        self.assertEqual(self.shortlist()['open'], [])
        before = path.read_bytes()
        self.assertEqual(self.run_weekly(pages={}).returncode, 2)
        self.assertEqual(path.read_bytes(), before)
        for config in ('{', '["relative"]', '["/fellowships-extractor-missing"]'):
            with self.subTest(config=config), patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': config}):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(verify_main(['--data-dir', str(self.directory)]), 2)
                self.assertEqual(path.read_bytes(), before)

    def test_corrupt_generated_evidence_stops_verification_without_overwriting_it(self):
        path = self.directory / 'generated-evidence.json'
        for contents in (b'{"opportunities": [', b'[]', b'{"opportunities": {}}'):
            with self.subTest(contents=contents):
                path.write_bytes(contents)
                result = self.run_weekly()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('generated-evidence.json', result.stderr)
                self.assertIn('unchanged', result.stderr)
                self.assertEqual(path.read_bytes(), contents)

    def test_invalid_live_search_config_is_fatal_before_replacing_evidence(self):
        self.assertEqual(self.run_weekly().returncode, 0)
        path = self.directory / 'generated-evidence.json'
        before = path.read_bytes()
        with (patch.dict(os.environ, {'FELLOWSHIPS_EXTRACTOR_ARGV': json.dumps([sys.executable]),
                                     'FELLOWSHIPS_SEARXNG_URL': 'not a URL'}),
              patch('fellowships_verify.fetch_page', return_value=None), redirect_stderr(io.StringIO())):
            self.assertEqual(verify_main(['--data-dir', str(self.directory)]), 2)
        self.assertEqual(path.read_bytes(), before)

    def test_conflicting_unknown_or_unapproved_evidence_is_held(self):
        for page in (self.page + 'Citizenship: FR\n', self.page + 'Enrollment: current students only\n',
                     self.page.replace('Citizenship: UK, IE\n', '')):
            with self.subTest(page=page):
                self.assertEqual(self.run_weekly().returncode, 0)
                result = self.run_weekly(pages={self.url: page})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {'verified': 0, 'held': 1})
                self.assertEqual(self.shortlist()['open'], [])
        self.put('verification-approvals.json', {})
        self.assertEqual(self.run_weekly(pages={}).returncode, 0)
        self.assertEqual(self.shortlist()['open'], [])

    def test_operator_review_and_status_file_are_not_overwritten(self):
        self.assertEqual(self.run_weekly().returncode, 0)
        path = self.directory / 'generated-evidence.json'
        record, = json.loads(path.read_bytes())['opportunities']
        record['id'] = 'operator-id'
        record['application_window'] = 'closed'
        self.put('reviewed.json', {'opportunities': [record]})
        self.put('status.json', {'operator state': 'untouched'})
        before = [(self.directory / name).read_bytes() for name in ('reviewed.json', 'status.json')]
        self.assertEqual(self.run_weekly().returncode, 0)
        self.assertEqual([(self.directory / name).read_bytes() for name in ('reviewed.json', 'status.json')], before)
        self.assertEqual(self.shortlist()['open'], [])
        entry, = self.shortlist()['closed']
        self.assertEqual(entry['id'], 'operator-id')

    def test_approved_search_result_resolves_only_the_named_official_gap(self):
        fallback = 'https://agency.example/2027/lab'
        self.approve(fallback=[fallback])
        pages = {self.url: self.page.replace('Citizenship: UK, IE', 'Citizenship: see authoritative guidance'),
                 fallback: 'Program: Example Lab\nIntake: Summer 2027\nCitizenship: UK\n'}
        search = {'eligibility citizenship': ['https://unapproved.example/trap', fallback]}
        result = self.run_weekly(pages=pages, search=search)
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = self.shortlist()['open']
        self.assertEqual(entry['eligibility'][0]['evidence']['source_url'], fallback)
        self.assertEqual(entry['eligibility'][0]['evidence']['method'], 'targeted_web')
        result = self.run_weekly(pages=pages, search={'eligibility citizenship': ['https://agency.example/other']})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.shortlist()['open'], [])
