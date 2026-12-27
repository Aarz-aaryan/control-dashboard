"""Test the weekly pass at the discovery input and saved document seams."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import fellowships
from fellowships_discovery import (
    SOURCES, discover, load_discovery, load_discovery_document, replay_fetch,
)

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "fellowships"
REPLAY = FIXTURES / "discovery"
NOW = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
SUMMER = "riverside-research-fellowship--summer-2027"
AUTUMN = "riverside-research-fellowship--autumn-2027"
ROLLING = "delta-fieldwork-studentship--rolling"


class DiscoveryTests(unittest.TestCase):
    def test_source_formats_keep_roundups_separate_and_merge_matching_intakes(self):
        document = discover(fetch=replay_fetch(REPLAY), now=NOW)
        self.assertEqual(document["status"], "ok")
        self.assertEqual([lead["id"] for lead in document["leads"]], [SUMMER, AUTUMN, ROLLING])
        summer, autumn, rolling = document["leads"]
        self.assertEqual(summer["organisation"], "Riverside Institute")
        self.assertEqual(summer["deadline"], "2026-12-30")
        self.assertEqual(summer["conflicts"], [])
        self.assertEqual(summer["sources"], ["opportunity_desk", "pathways_to_science"])
        self.assertEqual(summer["source_urls"], [
            "https://opportunitydesk.org/2026/12/25/riverside-summer-2027/",
            "https://www.pathwaystoscience.org/programhub.aspx?sort=SUM-Riverside",
        ])
        self.assertTrue(autumn["needs_review"])
        self.assertEqual(rolling["availability"], "rolling")
        self.assertEqual(document["roundups"], [{
            "title": "32 Summer Fellowships in Europe for U.S. Citizens",
            "url": "https://www.profellow.com/fellowships/summer-fellowships-in-europe/",
            "source": "profellow",
        }])
        self.assertEqual(document["ready"], [])

    def test_repeat_keeps_unlisted_intakes_and_all_known_source_links(self):
        replay = replay_fetch(REPLAY)
        first = discover(fetch=replay, now=NOW)

        def partial_fetch(url):
            if url == SOURCES["opportunity_desk"]["listing_url"]:
                raise OSError("offline")
            if url == SOURCES["profellow"]["listing_url"]:
                return "<html>Unexpected login page</html>"
            return replay(url)

        second = discover(fetch=partial_fetch, previous=first, now=NOW)
        self.assertEqual(second["status"], "partial")
        self.assertEqual(second["sources"]["opportunity_desk"]["status"], "failed")
        self.assertEqual(second["sources"]["profellow"]["status"], "failed")
        self.assertEqual(second["roundups"], first["roundups"])
        self.assertEqual([lead["id"] for lead in second["leads"]], [SUMMER, AUTUMN, ROLLING])
        summer, autumn, _ = second["leads"]
        self.assertTrue(autumn["retained"])
        self.assertEqual(summer["source_urls"], first["leads"][0]["source_urls"])
        self.assertEqual(summer["first_seen"], first["leads"][0]["first_seen"])

    def test_weekly_cli_preserves_operator_files_and_publishes_one_document(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            for name in (fellowships.SOURCE_FILE, fellowships.PROFILE_FILE):
                shutil.copy(FIXTURES / name, private / name)
            (private / "status.json").write_text('{"manual": "applied"}', encoding="utf-8")
            before = {path.name: path.read_bytes() for path in private.iterdir()}
            command = [sys.executable, "fellowships_discovery.py", "--data-dir", directory, "--replay", str(REPLAY)]
            for extra in (["--dry-run"], []):
                result = subprocess.run(command + extra, cwd=HERE.parent, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                if extra:
                    self.assertIsNone(load_discovery(directory))
                else:
                    self.assertEqual(load_discovery_document(directory), payload)
                self.assertEqual({name: (private / name).read_bytes() for name in before}, before)

    def test_corrupt_document_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "discovery.json"
            self.assertEqual(load_discovery_document(directory)["status"], "unconfigured")
            for corrupt in ("{", "[]", '{}'):
                path.write_text(corrupt, encoding="utf-8")
                self.assertEqual(load_discovery_document(directory)["status"], "invalid")
                with self.assertRaises(ValueError):
                    load_discovery(directory)

    def test_next_summer_changes_after_june(self):
        self.assertEqual(fellowships.priority_intake(NOW.date()), {"season": "summer", "year": 2027})
        self.assertEqual(fellowships.priority_intake(NOW.replace(year=2027, month=7).date()),
                         {"season": "summer", "year": 2028})


if __name__ == "__main__":
    unittest.main()
