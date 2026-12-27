"""Behaviour of the verified Fellowships shortlist (ticket #7).

One operator-captured official source runs through eligibility verification into
two visible buckets: open and later. Unresolved, ineligible and closed rounds are
counted but never listed.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import fellowships
import fellowships_api

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "fellowships")
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)

HIDDEN_IDS = (
    "unpaid-internship",
    "non-research-placement",
    "unresolved-evidence-gap",
    "ineligible-citizenship",
    "closed-round-2026",
)


def load_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return json.load(handle)


def ids(items):
    return [item["id"] for item in items]


class StubHandler:
    def __init__(self):
        self.response = None

    def _json(self, code, body):
        self.response = (code, json.loads(body.decode("utf-8")))


class ShortlistTests(unittest.TestCase):
    def shortlist(self, source=None, profile=None):
        return fellowships.build_shortlist(
            source if source is not None else load_fixture("source.json"),
            profile if profile is not None else load_fixture("profile.json"),
            now=NOW,
        )

    def test_open_bucket_lists_eligible_priority_intakes(self):
        payload = self.shortlist()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(ids(payload["open"]), ["summer-2027-uk-lab", "summer-2027-eu-institute"])

    def test_later_bucket_keeps_later_and_rolling_intakes_visible(self):
        payload = self.shortlist()
        self.assertEqual(ids(payload["later"]), ["autumn-2027-institute", "rolling-2028-programme"])

    def test_unresolved_ineligible_and_closed_are_hidden_but_counted(self):
        payload = self.shortlist()
        visible = ids(payload["open"] + payload["later"])
        for hidden in HIDDEN_IDS:
            self.assertNotIn(hidden, visible)
        self.assertEqual(
            payload["counts"],
            {"open": 2, "later": 2, "closed": 1, "unresolved": 1, "ineligible": 3},
        )
        self.assertEqual(sum(payload["counts"].values()), payload["source"]["record_count"])

    def test_item_carries_intake_deadline_link_and_eligibility_evidence(self):
        item = self.shortlist()["open"][0]
        self.assertEqual(item["intake"], "Summer 2027")
        self.assertEqual(item["deadline"], "2027-01-15")
        self.assertEqual(item["application_url"], "https://apply.research.example.org/summer-2027")
        self.assertEqual(
            [line["label"] for line in item["eligibility"]],
            ["Citizen of the UK or Ireland", "Graduating in 2027 or earlier"],
        )
        evidence = item["eligibility"][0]["evidence"]
        self.assertEqual(evidence["source_url"], "https://research.example.org/fellowships/eligibility")
        self.assertTrue(evidence["quote"])

    def test_experience_score_is_explained_and_independent_of_eligibility(self):
        strong, weak = self.shortlist()["open"]
        self.assertEqual(strong["score"], 7)
        self.assertIn("2 of 3", strong["score_explanation"])
        # The weaker fit is still eligible, so it stays on the confirmed list.
        self.assertEqual(weak["score"], 4)
        self.assertIn("publication", weak["score_explanation"])
        self.assertLess(weak["score"], strong["score"])

    def test_evidence_must_be_https_on_the_official_domain(self):
        source = load_fixture("source.json")
        source["opportunities"][0]["requirements"][0]["evidence"]["source_url"] = (
            "http://elsewhere.test/eligibility"
        )
        payload = self.shortlist(source=source)
        self.assertNotIn("summer-2027-uk-lab", ids(payload["open"] + payload["later"]))
        self.assertEqual(payload["counts"]["unresolved"], 2)

    def test_missing_profile_fact_is_unresolved_not_ineligible(self):
        profile = load_fixture("profile.json")
        profile.pop("graduation_year")
        payload = self.shortlist(profile=profile)
        self.assertEqual(
            payload["counts"],
            {"open": 0, "later": 1, "closed": 0, "unresolved": 5, "ineligible": 3},
        )

    def test_invalid_graduation_years_do_not_pass_a_maximum_year_requirement(self):
        for invalid in (-1, 0, 1999, 2100, '2027', True):
            with self.subTest(year=invalid):
                profile = {**load_fixture('profile.json'), 'graduation_year': invalid}
                payload = self.shortlist(profile=profile)
                hidden = {item['id']: item['bucket'] for item in payload['hidden']}
                self.assertEqual(hidden.get('summer-2027-uk-lab'), 'unresolved')
        source = load_fixture('source.json')
        source['opportunities'][0]['requirements'][1]['value'] = 2100
        hidden = {item['id']: item['bucket'] for item in self.shortlist(source=source)['hidden']}
        self.assertEqual(hidden.get('summer-2027-uk-lab'), 'unresolved')

    def test_malformed_source_is_rejected(self):
        with self.assertRaises(ValueError):
            fellowships.build_shortlist(
                {"opportunities": "not-a-list"}, load_fixture("profile.json"), now=NOW
            )


class EndpointTests(unittest.TestCase):
    def test_shortlist_route_is_registered(self):
        self.assertIn("/api/fellowships/shortlist", fellowships_api.SOURCES)

    def test_serve_returns_the_shortlist_as_json(self):
        handler = StubHandler()
        with patch.dict(os.environ, {"FELLOWSHIPS_DATA_DIR": FIXTURES}):
            fellowships_api.serve(handler, "/api/fellowships/shortlist")
        code, payload = handler.response
        self.assertEqual(code, 200)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(ids(payload["open"]), ["summer-2027-uk-lab", "summer-2027-eu-institute"])

    def test_missing_data_directory_reports_unconfigured(self):
        payload = fellowships.load_shortlist(data_dir="/nonexistent/fellowships-data")
        self.assertEqual(payload["status"], "unconfigured")
        self.assertEqual(payload["open"], [])
        self.assertTrue(payload["message"])

    def test_unreadable_json_reports_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "source.json"), "w", encoding="utf-8") as handle:
                handle.write("{")
            with open(os.path.join(tmp, "profile.json"), "w", encoding="utf-8") as handle:
                handle.write("{}")
            payload = fellowships.load_shortlist(data_dir=tmp)
        self.assertEqual(payload["status"], "invalid")
        self.assertTrue(payload["message"])


class DashboardRouteTests(unittest.TestCase):
    @contextmanager
    def dashboard(self, directory):
        import functools
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer

        import dashboard_server

        with tempfile.TemporaryDirectory() as served, patch.dict(os.environ, {'FELLOWSHIPS_DATA_DIR': directory}):
            fellowships_api.invalidate()
            with ThreadingHTTPServer(('127.0.0.1', 0),
                                     functools.partial(dashboard_server.Handler, directory=served)) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()

                def get_shortlist():
                    url = f'http://127.0.0.1:{server.server_port}/api/fellowships/shortlist'
                    with urllib.request.urlopen(url, timeout=5) as response:
                        return json.load(response)

                try:
                    yield get_shortlist
                finally:
                    server.shutdown()
                    fellowships_api.invalidate()

    def test_dashboard_server_serves_the_shortlist_route(self):
        with self.dashboard(FIXTURES) as get_shortlist:
            payload = get_shortlist()
        self.assertEqual(payload['status'], 'ok')
        self.assertEqual([item['score'] for item in payload['open']], [7, 4])
        self.assertEqual(payload['counts']['unresolved'], 1)

    def test_http_shortlist_reports_lead_progress_without_private_snapshots(self):
        stamp = '2027-01-08T09:00:00+00:00'
        outcomes = [
            {'id': 'fresh', 'status': 'confirmed', 'reason': 'Confirmed.', 'checked_at': stamp},
            {'id': 'failed', 'status': 'held', 'reason': 'Extractor timed out.', 'checked_at': stamp},
            {'id': 'queued', 'status': 'deferred', 'reason': 'Queued.', 'retained': True},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / 'profile.json').write_text('{}')
            (path / 'generated-evidence.json').write_text(json.dumps({
                'generated_at': stamp, 'opportunities': [], 'last_verified': [{'id': 'private snapshot'}],
                'check_order': ['private queue'], 'drafts': [{'id': 'private draft'}], 'outcomes': outcomes,
            }))
            with self.dashboard(directory) as get_shortlist:
                payload = get_shortlist()
        self.assertEqual(payload['verification_progress'], {'generated_at': stamp, 'outcomes': outcomes})
        self.assertNotIn('private', json.dumps(payload))
        self.assertEqual(payload['open'], [])

    def test_http_shortlist_closes_at_exact_cutoff_even_with_a_warm_cache(self):
        from fellowships_status import set_status

        current = datetime.fromisoformat('2027-01-15T22:58:59+00:00')

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return current.astimezone(tz)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            source = load_fixture('source.json')
            record = source['opportunities'][0]
            cutoff = '2027-01-15T23:59:00+01:00'
            record.update(deadline_at=cutoff, deadline_timezone='Europe/Zurich', application_window='open')
            (path / 'source.json').write_text(json.dumps(source))
            (path / 'profile.json').write_text(json.dumps(load_fixture('profile.json')))
            set_status(record['id'], 'applied', path, now=current)
            with (self.dashboard(directory) as get_shortlist,
                  patch('fellowships.datetime', Clock),
                  patch('fellowships_api.time', SimpleNamespace(time=lambda: current.timestamp()))):
                opened = next(item for item in get_shortlist()['open'] if item['id'] == record['id'])
                self.assertEqual(opened['deadline_at'], cutoff)
                self.assertTrue(opened['ready_to_apply'])
                current = datetime.fromisoformat('2027-01-15T22:59:00+00:00')
                payload = get_shortlist()
                self.assertNotIn(record['id'], ids(payload['open']))
                closed, = payload['closed']
                self.assertEqual(closed['id'], record['id'])
                self.assertFalse(closed['ready_to_apply'])


if __name__ == "__main__":
    unittest.main()
