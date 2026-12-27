"""The read-only Fellowships routes (ticket #8).

Each route is a loader plus a time to live. The discovery route reads the saved
document and never re-runs a fetch inside a dashboard request.
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from unittest import mock

import fellowships
import fellowships_api
import fellowships_discovery
import fellowships_status

HERE = os.path.dirname(os.path.abspath(__file__))
REPLAY = os.path.join(HERE, "fixtures", "fellowships", "discovery")
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


class FakeHandler:
    def __init__(self):
        self.status = None
        self.body = b""

    def _json(self, status, body):
        self.status = status
        self.body = body


class FellowshipsRouteTests(unittest.TestCase):
    def setUp(self):
        fellowships_api._cache.clear()

    def tearDown(self):
        fellowships_api._cache.clear()

    def data_dir(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        return directory

    def test_every_route_carries_a_loader_and_a_positive_ttl(self):
        self.assertIn(fellowships_api.SHORTLIST_PATH, fellowships_api.SOURCES)
        self.assertIn(fellowships_api.DISCOVERY_PATH, fellowships_api.SOURCES)
        for path, (loader, ttl) in fellowships_api.SOURCES.items():
            with self.subTest(path=path):
                self.assertTrue(callable(loader))
                self.assertGreater(ttl, 0)

    def test_the_discovery_route_serves_the_saved_document(self):
        data_dir = self.data_dir()
        written = fellowships_discovery.discover(
            fetch=fellowships_discovery.replay_fetch(REPLAY), now=NOW
        )
        fellowships_discovery.save_discovery(written, data_dir)
        handler = FakeHandler()
        with mock.patch.dict(os.environ, {fellowships.DATA_DIR_ENV: data_dir}):
            fellowships_api.serve(handler, fellowships_api.DISCOVERY_PATH)
        self.assertEqual(handler.status, 200)
        payload = json.loads(handler.body)
        self.assertEqual(payload["status"], written["status"])
        self.assertEqual(payload["generated_at"], written["generated_at"])
        self.assertEqual(
            [lead["id"] for lead in payload["leads"]],
            [lead["id"] for lead in written["leads"]],
        )

    def test_an_inflight_read_cannot_cache_data_from_before_invalidation(self):
        path = fellowships_api.DISCOVERY_PATH
        loaded = threading.Event()
        resume = threading.Event()

        def old_snapshot():
            loaded.set()
            if not resume.wait(5):
                raise TimeoutError("test did not release the read")
            return {"status": "old"}

        snapshots = iter((old_snapshot, lambda: {"status": "new"}))

        def loader():
            return next(snapshots)()
        with mock.patch.dict(fellowships_api.SOURCES, {path: (loader, 60)}):
            reader = threading.Thread(target=fellowships_api.serve, args=(FakeHandler(), path))
            reader.start()
            try:
                self.assertTrue(loaded.wait(5))
                fellowships_api.invalidate(path)
            finally:
                resume.set()
                reader.join(5)
            self.assertFalse(reader.is_alive())
            handler = FakeHandler()
            fellowships_api.serve(handler, path)
        self.assertEqual(json.loads(handler.body)["status"], "new")

    def test_an_unconfigured_discovery_route_still_answers(self):
        data_dir = self.data_dir()
        handler = FakeHandler()
        with mock.patch.dict(os.environ, {fellowships.DATA_DIR_ENV: data_dir}):
            fellowships_api.serve(handler, fellowships_api.DISCOVERY_PATH)
        self.assertEqual(handler.status, 200)
        payload = json.loads(handler.body)
        self.assertEqual(payload["status"], "unconfigured")
        self.assertEqual(payload["leads"], [])
        self.assertTrue(payload["message"])

    def test_reviewed_intakes_reach_shortlist_without_replacing_operator_records(self):
        data_dir = self.data_dir()
        source_dir = os.path.join(HERE, "fixtures", "fellowships")
        for name in ("source.json", "profile.json"):
            shutil.copy(os.path.join(source_dir, name), data_dir)
        source_path = os.path.join(data_dir, "source.json")
        with open(source_path, encoding="utf-8") as handle:
            operator_source = json.load(handle)
        operator = operator_source["opportunities"][0]
        operator["deadline"] = None
        original = json.dumps(operator_source)
        with open(source_path, "w", encoding="utf-8") as handle:
            handle.write(original)
        reviewed = dict(
            operator, id="riverside-2027", title="Riverside Research Fellowship",
            official_url="https://research.example.org/riverside/2027",
            reviewed_at=datetime.now(timezone.utc).isoformat(), deadline=None,
            application_window="open", date_conflict="Overlaps with an exam.",
            start_date="2027-06-01", end_date="2027-08-01", experience_signals=["unmatched"],
            lead_urls=["https://opportunitydesk.org/2026/12/25/riverside-summer-2027/"],
        )
        fallback = dict(operator["requirements"][0], evidence={
            "source_url": "https://partner.example.net/riverside-faq",
            "quote": "Applicants must be citizens of the UK or Ireland.",
            "retrieved_at": "2026-12-26", "method": "targeted_web",
        })
        reviewed["requirements"] = [fallback]
        unconfirmed = dict(reviewed, id="unconfirmed", requirements=[],
                           official_url="https://research.example.org/unconfirmed/2027")
        duplicate = dict(reviewed, id="alternate-id", official_url=operator["official_url"])
        forthcoming = dict(reviewed, id="future", official_url="https://research.example.org/future/2027",
                           application_window="forthcoming", date_conflict=None,
                           intake={"season": "autumn", "year": 2027})
        unmarked = dict(reviewed, id="unmarked", official_url="https://research.example.org/unmarked/2027",
                        requirements=[dict(fallback, evidence=dict(fallback["evidence"], method="official"))])
        archived = dict(reviewed, id="archived", application_window="closed",
                        reviewed_at=NOW.replace(year=2025).isoformat(),
                        official_url="https://research.example.org/archived/2027")
        fellowships_status.set_status("archived", fellowships_status.APPLIED, data_dir=data_dir, now=NOW)
        with open(os.path.join(data_dir, "reviewed.json"), "w", encoding="utf-8") as handle:
            json.dump({"opportunities": [reviewed, unconfirmed, duplicate, forthcoming, unmarked, archived]}, handle)

        handler = FakeHandler()
        with mock.patch.dict(os.environ, {fellowships.DATA_DIR_ENV: data_dir}):
            fellowships_api.serve(handler, fellowships_api.SHORTLIST_PATH)
        payload = json.loads(handler.body)
        entries = {item["id"]: item for item in payload["open"] + payload["later"]}
        self.assertIn(operator["id"], entries)
        self.assertNotIn("alternate-id", entries)
        self.assertNotIn("unconfirmed", entries)
        self.assertNotIn("unmarked", entries)
        self.assertEqual([item["id"] for item in payload["closed"]], ["archived"])
        self.assertIn(entries["future"], payload["later"])
        self.assertFalse(entries["future"]["ready_to_apply"])
        card = entries["riverside-2027"]
        self.assertEqual(card["lead_urls"], reviewed["lead_urls"])
        self.assertEqual(card["eligibility"][0]["evidence"], fallback["evidence"])
        self.assertEqual(card["score"], 1)
        self.assertEqual(card["start_date"], "2027-06-01")
        self.assertEqual(card["date_conflict"], "Overlaps with an exam.")
        self.assertFalse(card["ready_to_apply"])
        with open(source_path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), original)

    def test_shortlist_keeps_tracked_closed_intakes_without_an_apply_action(self):
        directory = self.data_dir()
        for name in (fellowships.SOURCE_FILE, fellowships.PROFILE_FILE):
            shutil.copyfile(os.path.join(HERE, "fixtures", "fellowships", name),
                            os.path.join(directory, name))
        fellowships_status.set_status("closed-round-2026", fellowships_status.APPLIED,
                                      data_dir=directory, now=NOW)
        handler = FakeHandler()
        with mock.patch.dict(os.environ, {fellowships.DATA_DIR_ENV: directory}):
            fellowships_api.serve(handler, fellowships_api.SHORTLIST_PATH)
        closed, = json.loads(handler.body)["closed"]
        self.assertEqual(closed["id"], "closed-round-2026")
        self.assertEqual(closed["application"]["status"], "applied")
        self.assertFalse(closed["ready_to_apply"])
        self.assertEqual(closed["application_window"], "closed")

    def test_the_shortlist_route_still_answers(self):
        data_dir = self.data_dir()
        source_dir = os.path.join(HERE, "fixtures", "fellowships")
        for name in (fellowships.SOURCE_FILE, fellowships.PROFILE_FILE):
            with open(os.path.join(source_dir, name), "rb") as handle:
                body = handle.read()
            with open(os.path.join(data_dir, name), "wb") as handle:
                handle.write(body)
        handler = FakeHandler()
        with mock.patch.dict(os.environ, {fellowships.DATA_DIR_ENV: data_dir}):
            fellowships_api.serve(handler, fellowships_api.SHORTLIST_PATH)
        self.assertEqual(handler.status, 200)
        payload = json.loads(handler.body)
        self.assertEqual(payload["status"], "ok")


if __name__ == "__main__":
    unittest.main()
