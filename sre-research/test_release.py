"""R1 safety checks. No external API or production installation is used."""

import io
import json
import os
import sqlite3
import stat
import tarfile
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError
from sqlalchemy import select

from adapters.sregym import SREGym, unpack
from configuration import EditSettings, Settings, update
from database import Archive, Base, Database, Problem
from deploy.switch import freeze
from providers.process import transport_environment
from runner.contract import parameters
from storage.archive import store_run, verified
from test_workspace import FakeGym, answer
from worker import ResearchWorker, optimizer


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = Database("sqlite:///" + str(self.root / "research.db"))
        self.addCleanup(self.db.engine.dispose)
        Base.metadata.create_all(self.db.engine)
        self.gym = FakeGym(self.root)
        self.w = ResearchWorker(self.db, self.root / "app", {"sregym": self.gym})
        self.w.start()
        self.plan = dict(
            stand=1,
            version=2,
            target="sregym-lite",
            purpose="development",
            confirm=True,
            cycles=1,
            attempts=1,
        )

    def revise(self, rev=0, **params):
        with self.db.session() as db:
            return update(db, EditSettings(previous=rev, values=Settings(**params)), "2000-01-01")

    def test_revision_and_execution_snapshot(self):
        self.revise(max_calls=12, agent_model="test/latest", trace_days=7)
        with self.assertRaises(Problem):
            self.revise(max_calls=13)
        with self.assertRaises(Problem):
            self.w.action("launch", dict(self.plan, settings_revision=0))
        job = self.w.action("launch", dict(self.plan, settings_revision=1))
        self.revise(1, max_calls=17)
        self.w.tick()
        r = self.w.run(job["run"])
        self.assertEqual(r["configuration"]["values"]["max_calls"], 12)
        self.assertNotEqual(r["configuration"]["values"]["agent_model"], "test/latest")
        self.assertEqual(
            self.w.state()["archives"][0]["review"]["trace_days"],
            (datetime.fromisoformat(r["ended"]) + timedelta(days=7)).date().isoformat(),
        )

    def test_can_optimize_with_stand_detached(self):
        job = self.w.action("launch", self.plan)
        self.w.tick()
        self.w.engines.clear()
        self.w.make_catalog()
        self.w.heartbeat()
        self.assertFalse(self.w.state()["engines"])
        self.w.action("optimize", dict(self.plan, runs=[job["run"]], method="prompt", template=1))
        with patch.object(optimizer, "generate", side_effect=answer) as generate:
            self.w.tick()
        self.assertEqual(generate.call_count, 1)
        self.assertEqual(self.w.state()["jobs"][0]["state"], "done")

    def test_archive_tamper_and_missing_files(self):
        self.w.action("launch", self.plan)
        self.w.tick()
        with self.db.session(False) as db:
            archive = db.scalar(select(Archive))
        path = verified(self.w.home, archive)
        next(path.rglob("request.json")).write_text("{}")
        with self.assertRaises(Problem):
            verified(self.w.home, archive)
        self.w.action("optimize", dict(self.plan, runs=[1], method="prompt", template=1))
        with patch.object(optimizer, "generate") as generate, self.assertLogs(level="ERROR"):
            self.w.tick()
        generate.assert_not_called()
        self.assertEqual(self.w.state()["jobs"][0]["state"], "failed")

    def test_archive_without_csv_and_untrusted_links(self):
        source = self.root / "0101_1200"
        source.mkdir()
        (source / "incomplete").write_bytes(b"unfinished")
        row = store_run(self.w.home, source)
        self.assertIsNone(row.content["summary"])
        self.assertEqual((verified(self.w.home, row) / "incomplete").read_bytes(), b"unfinished")
        link = source / "linked"
        try:
            link.symlink_to(self.root / "research.db")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            link.touch()
            original = Path.lstat

            def metadata(path):
                if path == link:
                    return os.stat_result((stat.S_IFLNK,) + (0,) * 9)
                return original(path)

            self.enterContext(patch.object(Path, "lstat", metadata))
        with self.assertRaises(ValueError):
            store_run(self.w.home, source)

    def test_no_unapproved_paths_or_provider_endpoints(self):
        for params in (
            {"base_url": "https://external.test/"},
            {"credential": "../../other"},
            {"agent_model": "--help"},
            {"max_calls": 0},
            {"api_key": "unsupported"},
            {"profile": "lite"},
        ):
            with self.assertRaises(ValidationError):
                Settings(**params)
        with self.assertRaises(Problem):
            SREGym("-o ProxyCommand=foo")
        c = parameters(Settings().model_dump())
        self.assertFalse({"project", "base_url", "credential", "optimizer_model"} & set(c))
        with patch.dict(
            os.environ, DATABASE_URL="not-forwarded", JWT_SECRET="not-forwarded", API_KEY="not-forwarded"
        ):
            self.assertFalse({"DATABASE_URL", "JWT_SECRET", "API_KEY"} & set(transport_environment()))

    def test_project_change_after_confirmation_is_rejected(self):
        from providers.yandex import describe, resolve

        f = self.root / "profile"
        f.touch(mode=0o600)
        if os.name == "nt":
            self.enterContext(patch("os.getuid", return_value=0, create=True))
            self.enterContext(
                patch.object(Path, "lstat", return_value=os.stat_result((stat.S_IFREG | 0o600,) + (0,) * 9))
            )
        profile = Settings().model_dump()
        values = dict(PROJECT="sandbox", BASE_URL="https://ai.api.cloud.yandex.net/v1", API_KEY="fixture")
        with (
            patch("providers.yandex.profile_path", return_value=f),
            patch("dotenv.dotenv_values", return_value=values),
        ):
            profile.update(describe(profile))
            self.assertNotIn("API_KEY", profile)
            self.assertNotIn("sandbox", str(profile))
            resolve(profile)
            values["PROJECT"] = "modified"
            with self.assertRaises(ValueError):
                resolve(profile)

    def test_seed_contains_no_private_history(self):
        state = self.w.state()
        self.assertEqual(state["runs"], [])
        self.assertEqual({v["label"] for v in state["versions"]}, {"v0", "v1", "v2"})
        for version in state["versions"]:
            self.assertFalse(version["report"].get("sources"))
            self.assertFalse(version["report"].get("optimizer_usage"))
            self.assertFalse(version["report"].get("input_sha256"))

    def test_only_explicit_verified_baseline_is_imported(self):
        version = self.w.state()["versions"][0]
        folder, _ = self.gym.execute(version, {}, self.root / "1", lambda *_: None)
        self.gym.folder = lambda name: self.root / name
        fresh = Database("sqlite:///" + str(self.root / "fresh.db"))
        self.addCleanup(fresh.engine.dispose)
        Base.metadata.create_all(fresh.engine)
        worker = ResearchWorker(fresh, self.root / "fresh", {"sregym": self.gym})
        registry = worker.home / "baseline-runs.json"
        registry.write_text(json.dumps({"../outside": version["label"]}))
        with self.assertRaises(Problem):
            worker.start()
        registry.write_text(json.dumps({folder.name: version["label"]}))
        worker.start()
        self.assertEqual([r["native"] for r in worker.state()["runs"]], [folder.name])

    def test_no_archive_traversal(self):
        tar = self.root / "file.tgz"
        with tarfile.open(tar, mode="w:gz") as out:
            item = tarfile.TarInfo("0101_1001/../../outside")
            item.size = 4
            out.addfile(item, io.BytesIO(b"data"))
        with self.assertRaises(ValueError):
            unpack(tar, self.root, "0101_1001")

    def test_early_stop_before_paid_optimizer(self):
        self.revise(stop_at_e2e=100)
        self.w.action("launch", dict(self.plan, cycles=3, method="prompt", template=1))
        with patch.object(optimizer, "generate") as generate:
            self.w.tick()
        generate.assert_not_called()
        self.assertEqual(len(self.w.state()["runs"]), 1)
        self.assertEqual(self.w.state()["jobs"][0]["state"], "done")

    def test_migration_only_after_idle_under_transaction_lock(self):
        path = self.root / "source.db"
        with closing(sqlite3.connect(path)) as old:
            old.execute("CREATE TABLE jobs (data TEXT)")
            old.execute("CREATE TABLE runs (data TEXT)")
            for state in ("queued", "building", "running", "optimizing"):
                old.execute("INSERT INTO jobs VALUES (?)", (json.dumps({"state": state}),))
                old.commit()
                self.assertFalse(freeze(path, lambda: self.fail("active service stopped")))
                old.execute("DELETE FROM jobs")
                old.commit()

            def check_lock():
                with (
                    closing(sqlite3.connect(path, timeout=0)) as writer,
                    self.assertRaises(sqlite3.OperationalError),
                ):
                    writer.execute("BEGIN IMMEDIATE")

            self.assertTrue(freeze(path, check_lock))
