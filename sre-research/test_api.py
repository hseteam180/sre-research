"""HTTP and database regression suite. No network, cluster, live keys or model calls."""

import json
import os
import secrets
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jwt
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

import inference
from auth import set_user
from database import Base, Database, Experiment, Prediction, Worker, one
from manage import IMPORT_ORDER, import_workspace
from studio import create_app
from test_workspace import FakeGym, answer
from worker import ResearchWorker, optimizer
from workspace import Workspace


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        url = "sqlite:///" + str(self.root / "research.sqlite3")
        with patch.dict(os.environ, DATABASE_URL=url):
            command.upgrade(Config(str(Path(__file__).with_name("alembic.ini"))), "head")
        self.db = Database(url)
        self.addCleanup(self.db.engine.dispose)
        self.worker = ResearchWorker(self.db, self.root / "worker", {"sregym": FakeGym(self.root)})
        self.worker.start()
        self.secret = secrets.token_urlsafe(36)
        self.app = create_app(self.db, self.secret)
        self.client = TestClient(self.app, base_url="http://localhost")
        self.addCleanup(self.client.close)
        self.plan = dict(version_id=1, stand_id=1, target="sregym-lite", purpose="development", confirm=True)
        self.key = {"Idempotency-Key": "test-key-1"}

    def login(self, role="researcher", username=None):
        username = username or role
        password = secrets.token_urlsafe(24)
        set_user(self.db, username, password, role)
        token = self.client.post("/auth/token", json={"username": username, "password": password})
        self.assertEqual(token.status_code, 200)
        self.client.headers["Authorization"] = "Bearer " + token.json()["access_token"]

    def launch(self, key="test-key-1", **changes):
        return self.client.post(
            "/experiments", json=dict(self.plan, **changes), headers={"Idempotency-Key": key}
        )

    def test_docs_ready_and_access_policy(self):
        c = self.client
        self.assertTrue(c.get("/health").json()["ready"])
        self.assertEqual(c.get("/info").status_code, 200)
        self.assertEqual(c.get("/docs").status_code, 200)
        self.assertEqual(c.get("/studio.py").status_code, 404)
        self.assertEqual(c.get("/info", headers={"Host": "outside"}).status_code, 400)
        paths = c.get("/openapi.json").json()["paths"]
        for path in ("/experiments", "/experiments/{id}/metrics", "/models/compare", "/forward"):
            self.assertIn(path, paths)
        self.assertTrue(paths["/experiments"]["post"]["security"])
        self.assertEqual(c.get("/api/state").status_code, 401)
        self.assertEqual(c.get("/experiments/1/metrics").status_code, 401)
        self.assertEqual(self.launch().status_code, 401)
        self.login("viewer")
        self.assertEqual(c.get("/experiments").status_code, 200)
        self.assertEqual(self.launch().status_code, 403)
        self.assertEqual(
            c.post(
                "/forward", headers=self.key, json=dict(version_id=1, incident="test", confirm=True)
            ).status_code,
            403,
        )
        self.assertEqual(c.get("/experiments/17").status_code, 404)
        self.assertEqual(
            c.post("/experiments", json=self.plan, headers={"Origin": "https://outside"}).status_code, 403
        )
        self.assertEqual(c.post("/api/launch", json=self.plan).status_code, 404)
        self.assertNotIn("token", c.get("/api/state").json())
        self.assertNotIn("password", c.get("/api/state").text)

    def test_admin_settings_pinning_and_archive_access(self):
        c = self.client
        self.login("viewer")
        initial = c.get("/settings").json()
        values = dict(initial["values"], agent_model="model/latest", judge_model="judge/latest", max_calls=19)
        payload = dict(previous=initial["revision"], values=values)
        self.assertEqual(c.post("/settings", json=payload).status_code, 403)
        self.login("admin")
        self.assertEqual(c.post("/settings", json=payload).status_code, 200)
        self.assertEqual(c.post("/settings", json=payload).status_code, 409)
        self.assertEqual(c.get("/info").json()["model"], "model/latest")
        self.assertEqual(self.launch("outdated-settings", settings_revision=0).status_code, 409)
        run = self.launch(settings_revision=1).json()
        self.assertEqual(run["configuration"]["values"]["judge_model"], "judge/latest")
        self.assertEqual(run["configuration"]["values"]["max_calls"], 19)
        self.worker.tick()
        state = c.get("/api/state").json()
        self.assertNotIn("items", state["archives"][0])
        key = state["archives"][0]["key"]
        result = c.get("/archives/" + key + "/attempts")
        self.assertEqual(result.status_code, 200)
        self.assertNotIn("raw-private", result.text)
        self.assertEqual(c.get("/archives/missing/attempts").status_code, 404)

    def test_http_history_permissions_and_preservation(self):
        c = self.client
        self.assertEqual(c.get("/stats").status_code, 401)
        self.assertEqual(c.delete("/history").status_code, 401)
        self.login()
        self.assertEqual(c.delete("/history").status_code, 403)
        self.assertEqual(self.launch().status_code, 201)
        self.worker.tick()
        before = c.get("/experiments/1").json()
        metrics = c.get("/experiments/1/metrics").json()
        attempts = c.get("/experiments/1/attempts").json()
        self.assertTrue(metrics["is_final"])
        self.assertTrue(attempts)
        config = Config(str(Path(__file__).with_name("alembic.ini")))
        with patch.dict(os.environ, DATABASE_URL=str(self.db.engine.url)):
            command.downgrade(config, "0002")
            command.upgrade(config, "head")
        self.assertEqual(before["id"], 1)
        self.login("admin")
        with patch.dict(os.environ, RESEARCH_PREVIEW="1"):
            self.assertEqual(c.delete("/history").status_code, 403)
        self.assertEqual(c.delete("/history", headers={"Origin": "https://outside"}).status_code, 403)
        count = c.get("/stats").json()["total_requests"]
        self.assertGreater(count, 0)
        self.assertEqual(c.delete("/history").json(), {"deleted": count})
        self.assertEqual(c.delete("/history").json(), {"deleted": 0})
        self.assertEqual(c.get("/experiments/1").json(), before)
        self.assertEqual(c.get("/experiments/1/metrics").json(), metrics)
        self.assertEqual(c.get("/experiments/1/attempts").json(), attempts)

    def test_http_quantiles(self):
        from http_history import record, summary

        for elapsed in (0.0, 100.0):
            record(self.db, "GET", "/info", 200, elapsed)
        with self.db.session(False) as db:
            self.assertEqual(
                summary(db).model_dump()["response_time_ms"],
                {"mean": 50, "p50": 50, "p90": 90, "p95": 95, "p99": 99},
            )

    def test_http_stats(self):
        self.login("admin")
        c = self.client
        c.delete("/history")
        self.assertIsNone(c.get("/stats").json()["response_time_ms"])
        c.get("/info?ignored=secret")
        single = c.get("/stats").json()["response_time_ms"]
        self.assertEqual(single["mean"], single["p99"])
        c.get("/experiments/987654")
        stats = c.get("/stats").json()
        self.assertEqual(stats["total_requests"], 2)
        self.assertEqual(stats["failed_requests"], 1)
        self.assertEqual(stats["successful_requests"], 1)
        self.assertEqual(stats["requests_by_status"], {"200": 1, "404": 1})
        self.assertEqual(stats["requests_by_route"], {"GET /info": 1, "GET /experiments/{id}": 1})
        times = stats["response_time_ms"]
        values = [times[q] for q in ("p50", "p90", "p95", "p99")]
        self.assertEqual(values, sorted(values))
        self.assertGreaterEqual(values[0], 0)

    def test_database_outage(self):
        with patch.object(self.db, "session", side_effect=OperationalError("select", {}, Exception())):
            response = self.client.get("/health")
            self.assertEqual(response.status_code, 503)
            self.assertFalse(response.json()["ready"])

    def test_migration_rejects_active_jobs(self):
        self.login()
        self.launch()
        snapshot = self.root / "active.sqlite3"
        with sqlite3.connect(snapshot) as old:
            for name in IMPORT_ORDER:
                old.execute(f"CREATE TABLE {name}(id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            old.execute("INSERT INTO jobs VALUES (1, ?)", (json.dumps({"state": "running"}),))
        old.close()
        dest = Database("sqlite:///" + str(self.root / "new.db"))
        self.addCleanup(dest.engine.dispose)
        Base.metadata.create_all(dest.engine)
        with self.assertRaisesRegex(ValueError, "активно"):
            import_workspace(dest, snapshot)
        self.assertFalse(Workspace(dest).state()["jobs"])

    def test_expiry_rotation_and_validation_do_not_echo_password(self):
        self.login()
        c = self.client
        token = c.headers["Authorization"].split()[-1]
        set_user(self.db, "researcher", secrets.token_hex(18), "viewer")
        self.assertEqual(c.get("/jobs").status_code, 401)
        payload = jwt.decode(token, self.secret, algorithms=["HS256"], audience="studio")
        payload.update(exp=int(time.time()) - 1, rev=2)
        c.headers["Authorization"] = "Bearer " + jwt.encode(payload, self.secret, algorithm="HS256")
        self.assertEqual(c.get("/jobs").status_code, 401)
        marker = secrets.token_hex(20)
        bad = c.post("/auth/token", json={"password": marker, "extra_field": marker})
        self.assertEqual(bad.status_code, 422)
        self.assertNotIn(marker, bad.text)
        self.assertEqual(
            c.post("/auth/token", json={"username": "absent", "password": marker}).status_code, 401
        )

    def test_create_permissions_and_conflicts(self):
        self.login()
        c = self.client
        self.assertEqual(self.launch(attempts=6).status_code, 422)
        self.assertEqual(self.launch(attempts=True).status_code, 422)
        self.assertEqual(self.launch(cycles=2, purpose="evaluation").status_code, 422)
        self.assertEqual(self.launch(confirm=False).status_code, 400)
        self.assertEqual(self.launch(stand_id=999).status_code, 404)
        self.assertEqual(self.launch(extra="invalid").status_code, 422)
        self.assertEqual(c.post("/experiments", json=self.plan).status_code, 422)
        stand = c.get("/stands").json()[-1]
        self.assertEqual(c.post("/stands", json=stand).status_code, 403)
        first = self.launch()
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.headers["Location"], "/experiments/1")
        self.assertEqual(first.json()["state"], "queued")
        self.assertEqual(self.launch().json()["id"], 1)
        self.assertEqual(self.launch(attempts=2).status_code, 409)
        self.assertEqual(self.launch("different-key").status_code, 409)
        self.assertEqual(len(c.get("/jobs").json()), 1)
        self.login(username="second")
        self.assertEqual(c.post("/jobs/1/stop").status_code, 403)
        self.login("admin")
        self.assertEqual(c.post("/stands", json=stand).status_code, 200)
        self.assertEqual(c.post("/jobs/1/stop").status_code, 200)
        self.assertEqual(c.get("/experiments/1").json()["state"], "stopped")
        self.assertFalse(self.worker.tick())

    def test_research_results_and_comparison(self):
        self.login()
        c = self.client
        for v in (1, 2):
            self.assertEqual(self.launch("experiment-" + str(v), version_id=v).status_code, 201)
            self.assertFalse(c.get(f"/experiments/{v}/metrics").json()["is_final"])
            self.worker.tick()
        data = c.get("/experiments?version_id=1&status=done&limit=1").json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["parameters"]["label"], "v0")
        self.assertTrue(data["items"][0]["plan"]["dataset_version"])
        self.assertNotIn("prompt", data["items"][0]["parameters"])
        self.assertEqual(c.get("/experiments/1/metrics").json()["scenarios"][0]["summary"]["e2e"], 1)
        self.assertNotIn("raw-private", c.get("/experiments/1/attempts").text)
        compare = "/models/compare?experiment_ids=1&experiment_ids=2"
        result = c.get(compare).json()
        self.assertTrue(result["comparable"])
        self.assertEqual(result["delta_avg_tokens"], [0, 0])
        with self.db.session() as db:
            db.get(Experiment, 1).dataset_version = None
        self.assertEqual(c.get(compare).status_code, 409)
        report = c.get(compare + "&strict=false").json()
        self.assertFalse(report["comparable"])
        self.assertTrue(report["warnings"])
        self.assertIsNone(report["delta_e2e"][1])

    def test_worker_unavailable_and_control_sample(self):
        self.login()
        self.launch(purpose="evaluation")
        self.worker.tick()
        args = dict(version_id=1, runs=[1], confirm=True, method="prompt", template_id=1)
        self.assertEqual(self.client.post("/optimizations", headers=self.key, json=args).status_code, 400)
        with self.db.session() as db:
            db.get(Worker, "sregym").heartbeat = 0
        self.assertEqual(self.launch("not-online").status_code, 503)
        self.assertFalse(self.client.get("/health").json()["worker_online"])
        self.assertTrue(self.client.get("/health").json()["ready"])

    def test_series_and_idempotent_retry(self):
        self.login()
        args = dict(version_id=3, cycles=3, method="prompt", template_id=1)
        self.launch(**args)
        with patch.object(optimizer, "generate", side_effect=answer):
            self.worker.tick()
        self.assertEqual(self.launch(**args).json()["id"], 1)
        self.assertEqual(self.client.get("/experiments").json()["total"], 3)
        self.assertEqual(len(self.client.get("/jobs/1").json()["candidates"]), 2)
        self.assertEqual(self.client.get("/api/state").status_code, 200)

    def test_prediction_provider_contract(self):
        from unittest.mock import Mock

        import httpx

        version = self.worker.state()["versions"][0]
        provider = dict(
            API_KEY=secrets.token_urlsafe(24),
            BASE_URL="https://ai.api.cloud.yandex.net/v1",
            PROJECT="test-folder",
        )
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": "inspect state"}}],
            "usage": {"total_tokens": 139},
        }
        with (
            patch("dotenv.dotenv_values", return_value=provider),
            patch.object(httpx, "post", return_value=response) as post,
        ):
            self.assertEqual(inference.predict(version, "incident"), ("inspect state", 139))
            self.assertEqual(post.call_args.args[0], "https://ai.api.cloud.yandex.net/v1/chat/completions")
            sent = post.call_args.kwargs["json"]
            self.assertEqual(sent["messages"][0]["content"], version["prompt"])
            self.assertEqual(sent["temperature"], version["temperature"])
            self.assertEqual(sent["max_tokens"], version["max_tokens"])
            self.assertNotIn("tools", sent)
            provider["BASE_URL"] = "https://example.invalid"
            with self.assertRaises(ValueError):
                inference.predict(version, "incident")
            self.assertEqual(post.call_count, 1)

    def test_forward_one_step_and_no_actions(self):
        self.login()
        args = dict(version_id=2, confirm=True, incident="test incident", observations=["service failed"])

        def consume():
            for _ in range(50):
                if inference.work_once(self.db):
                    return
                time.sleep(0.025)

        with patch.object(inference, "predict", return_value=("inspect service", 360)) as predictor:
            thread = threading.Thread(target=consume)
            thread.start()
            for _ in range(2):
                response = self.client.post("/forward", json=args, headers=self.key)
                self.assertEqual(response.json()["tokens"], 360)
            thread.join()
            predictor.assert_called_once()
        with self.db.session(False) as db:
            self.assertIsNone(db.scalar(select(Prediction)).message)
        self.assertEqual(self.client.get("/experiments").json()["total"], 0)

    def test_legacy_import_preserves_links_and_metrics_and_rolls_back(self):
        self.login()
        self.launch(version_id=3, cycles=3, method="workflow", template_id=2)
        with patch.object(optimizer, "generate", side_effect=answer):
            self.worker.tick()
        self.assertEqual(self.worker.state()["jobs"][0]["state"], "done")
        snapshot = self.root / "workspace.sqlite3"
        with sqlite3.connect(snapshot) as old, self.db.session(False) as db:
            state = self.worker.state()
            for name in IMPORT_ORDER:
                old.execute(f"CREATE TABLE {name}(id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
                for row in state[name]:
                    data = one(db, name, row["id"])
                    for key in ("owner", "request_key", "request_hash", "id", "configuration"):
                        data.pop(key, None)
                    if name == "runs":
                        data["plan"].pop("dataset_version")
                    old.execute(f"INSERT INTO {name} VALUES (?,?)", (row["id"], json.dumps(data)))
        old.close()
        dest = Database("sqlite:///" + str(self.root / "dest.db"))
        self.addCleanup(dest.engine.dispose)
        Base.metadata.create_all(dest.engine)
        import_workspace(dest, snapshot, check_only=True)
        self.assertFalse(Workspace(dest).state()["agents"])
        self.assertEqual(import_workspace(dest, snapshot)["runs"], 3)
        migrated = Workspace(dest)
        self.assertEqual(migrated.run(1)["summary"], self.worker.run(1)["summary"])
        self.assertEqual(migrated.state()["versions"][0]["parent"], 4)
        self.assertEqual(migrated.state()["jobs"][0]["candidates"], [4, 5])
        self.assertEqual(migrated.state()["jobs"][0]["run"], 3)
        for key in (1, 2, 3):
            old_run = self.worker.run(key)
            saved = migrated.run(key)
            for k in ("items", "summary", "id", "version", "cycle", "native", "job"):
                self.assertEqual(old_run[k], saved[k])
            self.assertIsNone(saved["configuration"])
        self.assertFalse(migrated.run(1)["plan"]["dataset_version"])
        with self.assertRaises(ValueError):
            import_workspace(dest, snapshot)
