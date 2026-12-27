import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import fellowships_research


class ResearchCLI(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.directory = Path(directory)
        self.paths = {
            'discovery.json': json.dumps({'leads': [
                {'id': 'example', 'program': 'Example Research Summer 2027',
                 'organisation': 'Not a query term', 'applicant': 'private marker'},
                {'id': 'other', 'program': 'Other Program'},
            ], 'roundups': [{'id': 'roundup', 'program': 'Roundup'}]}),
            'profile.json': 'unreadable private marker',
        }
        for name, value in self.paths.items():
            (self.directory / name).write_text(value)
        self.enterContext(patch.dict(os.environ, {
            'FELLOWSHIPS_SEARXNG_URL': 'http://127.0.0.1:8888/search',
        }))

    def run_cli(self, http_open, lead='example', topic='citizenship'):
        self.out, self.err = io.StringIO(), io.StringIO()
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return fellowships_research.main(
                ['--data-dir', str(self.directory), lead, topic], http_open=http_open)

    def test_one_public_query_returns_only_candidate_urls_without_writes(self):
        calls = []

        def http_open(request, *, timeout):
            calls.append(request.full_url)
            self.assertGreater(timeout, 0)
            return io.BytesIO(json.dumps({'results': [
                {'url': 'https://example.org/faq', 'content': 'Eligibility confirmed!'},
                {'url': 'https://example.org/faq'},
                {'url': 'javascript:alert(1)'},
                {'url': 'http://partner.example/info'},
            ]}).encode())

        self.assertEqual(self.run_cli(http_open), 0)
        self.assertEqual(len(calls), 1)
        endpoint = urlsplit(calls[0])
        self.assertEqual((endpoint.netloc, endpoint.path), ('127.0.0.1:8888', '/search'))
        self.assertEqual(parse_qs(endpoint.query), {
            'q': ['"Example Research Summer 2027" eligibility citizenship'],
            'format': ['json'],
        })
        self.assertEqual(json.loads(self.out.getvalue()), {
            'source_urls': ['https://example.org/faq', 'http://partner.example/info'],
        })
        self.assertEqual({path.name: path.read_text() for path in self.directory.iterdir()}, self.paths)

    def test_roundup_unknown_lead_and_free_form_topic_never_search(self):
        def unexpected_http(*args, **kwargs):
            self.fail('unexpected search')

        for lead in ('roundup', 'unknown'):
            self.assertEqual(self.run_cli(unexpected_http, lead=lead), 2)
        with self.assertRaises(SystemExit) as error:
            self.run_cli(unexpected_http, topic='private free-form input')
        self.assertEqual(error.exception.code, 2)

    def test_unconfigured_service_never_searches(self):
        with patch.dict(os.environ, {'FELLOWSHIPS_SEARXNG_URL': ''}):
            self.assertEqual(self.run_cli(lambda *a, **kw: self.fail('unexpected search')), 2)
        self.assertIn('FELLOWSHIPS_SEARXNG_URL', self.err.getvalue())

    def test_transport_failure_does_not_leak_request_details(self):
        def disconnected(*args, **kwargs):
            raise TimeoutError('sensitive request details')

        self.assertEqual(self.run_cli(disconnected), 1)
        self.assertEqual(self.out.getvalue(), '')
        self.assertNotIn('sensitive request details', self.err.getvalue())

    def test_empty_results_with_engine_failure_are_not_evidence(self):
        body = b'{"results": [], "unresponsive_engines": [["engine", "CAPTCHA"]]}'
        self.assertEqual(self.run_cli(lambda *a, **kw: io.BytesIO(body)), 1)
        self.assertEqual(json.loads(self.out.getvalue()), {'source_urls': []})
        self.assertIn('unresponsive engines', self.err.getvalue())

    def test_truncated_http_response_fails_cleanly(self):
        from http.client import IncompleteRead

        def truncated(*args, **kwargs):
            raise IncompleteRead(b'partial response')

        self.assertEqual(self.run_cli(truncated), 1)
        self.assertEqual(self.out.getvalue(), '')
