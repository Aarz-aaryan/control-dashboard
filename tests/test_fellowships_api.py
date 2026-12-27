"""The read-only Fellowships routes (ticket #8).

Each route is a loader plus a time to live. The discovery route reads the saved
document and never re-runs a fetch inside a dashboard request.
"""
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import fellowships
import fellowships_api
import fellowships_discovery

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
