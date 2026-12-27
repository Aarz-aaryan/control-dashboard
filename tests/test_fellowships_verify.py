import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from fellowships import load_shortlist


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

    def run_weekly(self, *, mode='all', pages=None, search=None):
        self.put('replay.json', {'pages': {self.url: self.page} if pages is None else pages,
                                 'search': search or {}})
        return subprocess.run([sys.executable, 'fellowships_verify.py', '--data-dir', str(self.directory),
                               '--replay', str(self.directory / 'replay.json'), '--now', '2027-01-01T00:00:00Z'],
                              env={**os.environ, 'FELLOWSHIPS_EXTRACTOR_ARGV':
                                   json.dumps([sys.executable, str(self.stub.resolve()), mode])},
                              text=True, capture_output=True, timeout=10)

    def shortlist(self):
        from datetime import datetime
        return load_shortlist(self.directory, datetime.fromisoformat('2027-01-01T00:00:00+00:00'))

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
