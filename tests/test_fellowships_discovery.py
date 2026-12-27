"""Weekly discovery across the reused lead sources (ticket #8).

A bounded pass over three configured listing pages turns into leads merged by
program and intake. Summer 2027 comes first, later and rolling intakes stay
visible, date conflicts are flagged instead of presented as ready, and a
repeat run never drops an intake or overwrites operator state.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone

import fellowships
import fellowships_discovery
from fellowships_discovery import discover, replay_fetch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures", "fellowships")
REPLAY = os.path.join(FIXTURES, "discovery")
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)

EMPTY_PAGE = "<html><body><p>No programmes match your filters.</p></body></html>"

EXPECTED_IDS = [
    "riverside-summer-research-fellowship--summer-2027",
    "coastal-climate-modelling-internship--summer-2027",
    "orbital-mechanics-research-fellowship--summer-2027",
    "lakeside-marine-biology-studentship--autumn-2027",
    "delta-rolling-fieldwork-bursary--rolling",
    "highland-data-science-fellowship--summer-2026",
]


def listing_url(source):
    return fellowships_discovery.SOURCES[source]["listing_url"]


def ids(items):
    return [item["id"] for item in items]


def by_id(document):
    return {lead["id"]: lead for lead in document["leads"]}


class DiscoveryTests(unittest.TestCase):
    def discover(self, fetch=None, previous=None):
        return fellowships_discovery.discover(
            fetch=fetch or fellowships_discovery.replay_fetch(REPLAY),
            previous=previous,
            now=NOW,
        )

    def test_a_pass_merges_duplicate_leads_by_program_and_intake(self):
        document = self.discover()
        self.assertEqual(document["status"], "ok")
        self.assertEqual(ids(document["leads"]), EXPECTED_IDS)
        merged = by_id(document)["riverside-summer-research-fellowship--summer-2027"]
        self.assertEqual(merged["sources"], ["profellow", "opportunity_desk"])
        self.assertEqual(merged["organisation"], "Riverside Institute of Technology")
        self.assertEqual(merged["deadline"], "2027-01-15")

    def test_summer_2027_leads_come_first_then_later_then_rolling_then_closed(self):
        document = self.discover()
        priorities = [lead["priority"] for lead in document["leads"]]
        self.assertEqual(priorities, [True, True, True, False, False, False])
        self.assertEqual([lead["availability"] for lead in document["leads"]], [
            "open",
            "forthcoming",
            "forthcoming",
            "forthcoming",
            "rolling",
            "closed",
        ])
        self.assertEqual(document["priority_intake"], {"season": "summer", "year": 2027})
        self.assertEqual(document["counts"]["rolling"], 1)
        self.assertEqual(document["counts"]["closed"], 1)

    def test_date_conflicts_are_flagged_and_never_ready_to_apply(self):
        document = self.discover()
        conflicts = by_id(document)
        outside = conflicts["coastal-climate-modelling-internship--summer-2027"]
        self.assertTrue(outside["needs_review"])
        self.assertEqual(
            outside["conflicts"], ["deadline falls outside the stated intake window"]
        )
        unparsed = conflicts["orbital-mechanics-research-fellowship--summer-2027"]
        self.assertIsNone(unparsed["deadline"])
        self.assertEqual(
            unparsed["conflicts"], ["deadline is not in ISO YYYY-MM-DD form"]
        )
        self.assertEqual(
            sorted(document["conflicts"]),
            [
                "coastal-climate-modelling-internship--summer-2027",
                "orbital-mechanics-research-fellowship--summer-2027",
            ],
        )
        self.assertNotIn("coastal-climate-modelling-internship--summer-2027", document["ready"])
        self.assertNotIn("orbital-mechanics-research-fellowship--summer-2027", document["ready"])
        self.assertIn("riverside-summer-research-fellowship--summer-2027", document["ready"])

    def test_a_repeat_run_keeps_intakes_that_the_source_stopped_listing(self):
        first = self.discover()

        def listing_without_items(url):
            if url == listing_url("opportunity_desk"):
                return EMPTY_PAGE
            return fellowships_discovery.replay_fetch(REPLAY)(url)

        second = self.discover(fetch=listing_without_items, previous=first)
        self.assertEqual(second["status"], "partial")
        self.assertEqual(second["sources"]["opportunity_desk"]["status"], "empty")
        self.assertTrue(second["sources"]["opportunity_desk"]["error"])
        self.assertEqual(ids(second["leads"]), EXPECTED_IDS)
        kept = by_id(second)["delta-rolling-fieldwork-bursary--rolling"]
        self.assertTrue(kept["retained"])
        self.assertEqual(kept["first_seen"], by_id(first)["delta-rolling-fieldwork-bursary--rolling"]["first_seen"])
        self.assertFalse(by_id(second)["riverside-summer-research-fellowship--summer-2027"]["retained"])

    def test_a_failed_source_never_erases_its_previous_leads(self):
        first = self.discover()

        def listing_that_fails(url):
            if url == listing_url("profellow"):
                raise OSError("simulated source outage")
            return fellowships_discovery.replay_fetch(REPLAY)(url)

        second = self.discover(fetch=listing_that_fails, previous=first)
        self.assertEqual(second["status"], "partial")
        self.assertEqual(second["sources"]["profellow"]["status"], "failed")
        self.assertIn("simulated source outage", second["sources"]["profellow"]["error"])
        self.assertEqual(ids(second["leads"]), EXPECTED_IDS)
        found = by_id(second)
        for lead_id in (
            "lakeside-marine-biology-studentship--autumn-2027",
            "highland-data-science-fellowship--summer-2026",
        ):
            self.assertTrue(found[lead_id]["retained"], lead_id)
        republished = found["riverside-summer-research-fellowship--summer-2027"]
        self.assertFalse(republished["retained"])
        self.assertEqual(republished["sources"], ["opportunity_desk"])

    def test_every_source_failing_keeps_the_previous_document(self):
        first = self.discover()

        def everything_fails(url):
            raise OSError("network down")

        second = self.discover(fetch=everything_fails, previous=first)
        self.assertEqual(second["status"], "failed")
        self.assertEqual(ids(second["leads"]), EXPECTED_IDS)

    def test_only_the_configured_https_listing_pages_are_fetched(self):
        seen = []

        def recording_fetch(url):
            seen.append(url)
            return fellowships_discovery.replay_fetch(REPLAY)(url)

        self.discover(fetch=recording_fetch)
        self.assertEqual(seen, [spec["listing_url"] for spec in fellowships_discovery.SOURCES.values()])
        for url in seen:
            self.assertTrue(url.startswith("https://"), url)

    def test_the_default_fetch_refuses_hosts_outside_the_configured_sources(self):
        with self.assertRaises(ValueError):
            fellowships_discovery.fetch_page("https://example.net/fellowships/")
        with self.assertRaises(ValueError):
            fellowships_discovery.fetch_page("http://www.profellow.com/fellowships/")

    def test_saving_keeps_operator_state_and_never_touches_the_shortlist_source(self):
        document = self.discover()
        with tempfile.TemporaryDirectory() as data_dir:
            for name in (fellowships.SOURCE_FILE, fellowships.PROFILE_FILE):
                shutil.copy(os.path.join(FIXTURES, name), os.path.join(data_dir, name))
            with open(os.path.join(data_dir, fellowships.SOURCE_FILE), "rb") as handle:
                before = handle.read()

            path = fellowships_discovery.save_discovery(document, data_dir)

            self.assertEqual(path, os.path.join(data_dir, fellowships_discovery.DISCOVERY_FILE))
            with open(os.path.join(data_dir, fellowships.SOURCE_FILE), "rb") as handle:
                self.assertEqual(handle.read(), before)
            self.assertEqual(
                sorted(os.listdir(data_dir)),
                sorted([fellowships.SOURCE_FILE, fellowships.PROFILE_FILE, fellowships_discovery.DISCOVERY_FILE]),
            )
            self.assertEqual(ids(fellowships_discovery.load_discovery(data_dir)["leads"]), EXPECTED_IDS)

    def test_loading_a_corrupt_document_fails_instead_of_dropping_history(self):
        with tempfile.TemporaryDirectory() as data_dir:
            with open(os.path.join(data_dir, fellowships_discovery.DISCOVERY_FILE), "w") as handle:
                handle.write("{")
            with self.assertRaises(ValueError):
                fellowships_discovery.load_discovery(data_dir)

    def test_the_weekly_entrypoint_prints_exactly_one_json_document(self):
        with tempfile.TemporaryDirectory() as data_dir:
            result = subprocess.run(
                [sys.executable, "fellowships_discovery.py", "--data-dir", data_dir, "--replay", REPLAY],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            printed = result.stdout.strip()
            self.assertTrue(printed.startswith("{"), result.stdout)
            self.assertTrue(printed.endswith("}"), result.stdout)
            document = json.loads(printed)
            self.assertEqual(ids(document["leads"]), EXPECTED_IDS)
            saved = fellowships_discovery.load_discovery(data_dir)
            self.assertEqual(ids(saved["leads"]), EXPECTED_IDS)

    def test_a_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as data_dir:
            result = subprocess.run(
                [
                    sys.executable,
                    "fellowships_discovery.py",
                    "--data-dir",
                    data_dir,
                    "--replay",
                    REPLAY,
                    "--dry-run",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            json.loads(result.stdout.strip())
            self.assertFalse(os.path.exists(os.path.join(data_dir, fellowships_discovery.DISCOVERY_FILE)))


class PriorityWindowTests(unittest.TestCase):
    def test_the_priority_intake_follows_the_calendar(self):
        self.assertEqual(fellowships.priority_intake(date(2026, 12, 26)), {"season": "summer", "year": 2027})
        self.assertEqual(fellowships.priority_intake(date(2027, 3, 1)), {"season": "summer", "year": 2027})
        self.assertEqual(fellowships.priority_intake(date(2027, 6, 30)), {"season": "summer", "year": 2027})
        self.assertEqual(fellowships.priority_intake(date(2027, 9, 1)), {"season": "summer", "year": 2028})

    def test_a_later_calendar_closes_the_summer_intake_instead_of_relisting_it(self):
        with open(os.path.join(FIXTURES, fellowships.SOURCE_FILE)) as handle:
            source = json.load(handle)
        with open(os.path.join(FIXTURES, fellowships.PROFILE_FILE)) as handle:
            profile = json.load(handle)
        todays = fellowships.build_shortlist(
            source, profile, now=datetime(2026, 12, 26, tzinfo=timezone.utc)
        )
        self.assertEqual(ids(todays["open"]), ["summer-2027-uk-lab", "summer-2027-eu-institute"])
        later = fellowships.build_shortlist(
            source, profile, now=datetime(2027, 10, 1, tzinfo=timezone.utc)
        )
        self.assertEqual(ids(later["open"]), [])
        self.assertEqual(ids(later["later"]), ["rolling-2028-programme"])
        self.assertEqual(later["counts"]["closed"], 4)


class OfficialEvidenceTests(unittest.TestCase):
    """A targeted web answer marks provenance; it never establishes eligibility."""

    def answer(self, **overrides):
        answer = {
            "source_url": "https://www.profellow.com/fellowships/riverside-summer-research-fellowship/",
            "quote": "All participants receive a stipend of 4,000 GBP.",
            "retrieved_at": "2026-12-26",
        }
        answer.update(overrides)
        return answer

    def lead(self, **overrides):
        lead = {
            "id": "riverside-summer-research-fellowship--summer-2027",
            "program": "Riverside Summer Research Fellowship",
            "official_url": "https://www.profellow.com/fellowships/riverside-summer-research-fellowship/",
        }
        lead.update(overrides)
        return lead

    def test_a_quoted_answer_on_the_official_host_is_marked_official(self):
        lead = self.lead()
        marked = fellowships_discovery.mark_official_evidence(lead, self.answer())
        self.assertEqual(
            marked["verification"],
            {
                "status": fellowships_discovery.OFFICIAL,
                "method": fellowships_discovery.TARGETED_WEB,
                "source_url": self.answer()["source_url"],
                "quote": self.answer()["quote"],
                "retrieved_at": self.answer()["retrieved_at"],
                "host": "www.profellow.com",
                "problem": None,
            },
        )
        self.assertNotIn("verification", lead, "marking must not mutate the caller's lead")
        self.assertNotIn("eligibility", marked)

    def test_an_unquoted_or_foreign_answer_stays_unverified(self):
        cases = (
            (self.answer(quote="   "), "evidence has no quote"),
            (self.answer(source_url="http://www.profellow.com/x"), "evidence must be an https URL"),
            (self.answer(source_url="https://elsewhere.example.net/x"), "evidence is not on the official domain"),
            (self.answer(retrieved_at=""), "evidence has no retrieval date"),
            (self.answer(source_url=""), "evidence is missing"),
        )
        for answer, problem in cases:
            with self.subTest(problem=problem):
                marked = fellowships_discovery.mark_official_evidence(self.lead(), answer)
                self.assertEqual(marked["verification"]["status"], fellowships_discovery.UNVERIFIED)
                self.assertEqual(marked["verification"]["problem"], problem)
                self.assertIsNone(marked["verification"]["source_url"])
                self.assertIsNone(marked["verification"]["quote"])

    def test_nothing_is_official_without_an_answer(self):
        marked = fellowships_discovery.mark_official_evidence(self.lead(), None)
        self.assertEqual(marked["verification"]["status"], fellowships_discovery.UNVERIFIED)
        self.assertIsNone(marked["verification"]["method"])
        self.assertEqual(marked["verification"]["problem"], "no targeted web answer for this lead")

    def test_lead_text_never_establishes_eligibility(self):
        marked = fellowships_discovery.mark_official_evidence(
            self.lead(),
            self.answer(quote="Open to every UK and Irish citizen. No requirements at all."),
        )
        for key in ("eligibility", "requirements", "ineligible", "bucket"):
            self.assertNotIn(key, marked)
        self.assertEqual(marked["verification"]["status"], fellowships_discovery.OFFICIAL)


class DiscoveryAnswerTests(unittest.TestCase):
    """Answers arrive from the targeted web pass; a weekly run carries them forward."""

    def setUp(self):
        self.fetch = replay_fetch(REPLAY)
        self.answer = {
            "source_url": "https://www.profellow.com/fellowships/riverside-summer-research-fellowship/",
            "quote": "All participants receive a stipend of 4,000 GBP.",
            "retrieved_at": "2026-12-26",
        }
        self.lead_id = "riverside-summer-research-fellowship--summer-2027"

    def test_answers_mark_their_lead_and_leave_the_rest_unverified(self):
        document = discover(
            fetch=self.fetch, now=NOW, answers={self.lead_id: self.answer}
        )
        found = by_id(document)
        self.assertEqual(found[self.lead_id]["verification"]["status"], fellowships_discovery.OFFICIAL)
        self.assertEqual(
            found[self.lead_id]["verification"]["retrieved_at"], "2026-12-26"
        )
        self.assertEqual(
            found["lakeside-marine-biology-studentship--autumn-2027"]["verification"]["status"],
            fellowships_discovery.UNVERIFIED,
        )

    def test_a_marking_survives_a_run_with_no_fresh_answer(self):
        first = discover(fetch=self.fetch, now=NOW, answers={self.lead_id: self.answer})
        second = discover(fetch=self.fetch, previous=first, now=NOW)
        self.assertEqual(
            by_id(second)[self.lead_id]["verification"],
            by_id(first)[self.lead_id]["verification"],
        )

    def test_a_fresh_answer_replaces_the_carried_marking(self):
        first = discover(fetch=self.fetch, now=NOW, answers={self.lead_id: self.answer})
        fresher = dict(self.answer, retrieved_at="2026-12-27", quote="Riverside pays 5,000 GBP.")
        second = discover(
            fetch=self.fetch, previous=first, now=NOW, answers={self.lead_id: fresher}
        )
        self.assertEqual(by_id(second)[self.lead_id]["verification"]["quote"], "Riverside pays 5,000 GBP.")
        self.assertEqual(by_id(second)[self.lead_id]["verification"]["retrieved_at"], "2026-12-27")

    def test_every_lead_carries_a_verification_record(self):
        document = discover(fetch=self.fetch, now=NOW)
        for lead in document["leads"]:
            with self.subTest(lead=lead["id"]):
                self.assertIsInstance(lead["verification"], dict)
                self.assertIn(
                    lead["verification"]["status"],
                    (fellowships_discovery.OFFICIAL, fellowships_discovery.UNVERIFIED),
                )


class AdapterLimitTests(unittest.TestCase):
    """A synthetic selector set is not production proof, and it says so."""

    def test_every_adapter_is_declared_unverified(self):
        for name, spec in fellowships_discovery.SOURCES.items():
            with self.subTest(source=name):
                self.assertIn("adapter_verified", spec)
                self.assertIs(spec["adapter_verified"], False)

    def test_the_document_repeats_the_unverified_flag_per_source(self):
        document = discover(fetch=replay_fetch(REPLAY), now=NOW)
        self.assertEqual(sorted(document["sources"]), sorted(fellowships_discovery.SOURCES))
        for name, entry in document["sources"].items():
            with self.subTest(source=name):
                self.assertIs(entry["adapter_verified"], False)
                self.assertEqual(
                    entry["name"], fellowships_discovery.SOURCES[name]["name"]
                )


class DiscoveryDocumentTests(unittest.TestCase):
    """The dashboard reads the saved document through one fail-closed loader."""

    def test_an_absent_document_reports_unconfigured(self):
        with tempfile.TemporaryDirectory() as data_dir:
            document = fellowships_discovery.load_discovery_document(data_dir)
        self.assertEqual(document["status"], "unconfigured")
        self.assertEqual(document["leads"], [])
        self.assertIsNone(document["counts"])
        self.assertTrue(document["message"])

    def test_a_corrupt_document_reports_invalid(self):
        with tempfile.TemporaryDirectory() as data_dir:
            with open(
                os.path.join(data_dir, fellowships_discovery.DISCOVERY_FILE),
                "w",
                encoding="utf-8",
            ) as handle:
                handle.write("{not json")
            document = fellowships_discovery.load_discovery_document(data_dir)
        self.assertEqual(document["status"], "invalid")
        self.assertIn("unreadable", document["message"])
        self.assertEqual(document["leads"], [])

    def test_a_saved_document_is_served_as_written(self):
        with tempfile.TemporaryDirectory() as data_dir:
            written = discover(fetch=replay_fetch(REPLAY), now=NOW)
            fellowships_discovery.save_discovery(written, data_dir)
            served = fellowships_discovery.load_discovery_document(data_dir)
        self.assertEqual(served["status"], written["status"])
        self.assertEqual(ids(served["leads"]), ids(written["leads"]))
        self.assertEqual(served["generated_at"], written["generated_at"])


if __name__ == "__main__":
    unittest.main()
