"""Offline tests: local SQLite, native SREGym CSV and traces, no provider connection."""

import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import executor
import metrics
from database import Base, Database, Problem
from worker import ResearchWorker, optimizer
from workspace import Workspace


class FakeGym:
    def __init__(self, path):
        self.results = path
        self.problems = ["sample_incident"]
        self.called = []

    def execute(self, version, plan, work, progress):
        self.called.append(version["label"])
        folder = self.results / ("0101_" + work.name.zfill(4))
        directory = folder / "yandex_sre/sample_incident/run_1"
        step = directory / "steps/step_01"
        step.mkdir(parents=True)
        request = dict(
            model="gpt://dry/" + version["model"],
            max_tokens=version["max_tokens"],
            temperature=version["temperature"],
            messages=[
                dict(role="system", content=version["prompt"]),
                dict(role="user", content="raw-private"),
            ],
        )
        (step / "request.json").write_text(json.dumps(request))
        (directory / "mini_sre_transcript.jsonl").write_text(
            json.dumps(dict(type="model_call", call=1, stage="diagnosis")) + "\n"
        )
        (directory / "mini_sre_results_scenario.json").write_text(
            json.dumps({"usage_metrics": {"total_tokens": 225}})
        )
        progress("running", folder)
        row = dict(
            problem_id=self.problems[0],
            attempt=1,
            run_status="complete",
            prompt_version=version["label"],
            prompt_sha256=version["sha"],
        )
        row.update(
            {
                "Diagnosis.success": "True",
                "Mitigation.success": "True",
                "Diagnosis.dimensions": "{'D1': {'name':'Fault Localization','score':0.75}}",
                "Diagnosis.submission": "api-key: raw-private",
            }
        )
        with (folder / metrics.SOURCE_NAME).open("w") as stream:
            writer = csv.DictWriter(stream, row)
            writer.writeheader()
            writer.writerow(row)
        return folder, 0


def answer(instruction, payload, model, env):
    assert "raw-private" not in payload and "sample_incident" not in payload
    new = json.loads(payload)["base_prompt"] + "Review evidence.\n"
    return dict(system_prompt=new, changes=[dict(refs=["T1:1"], observation="A", change="B", check="C")]), {
        "total_tokens": 101
    }


class StudioTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.gym = FakeGym(self.root)
        self.database = Database("sqlite:///" + str(self.root / "research.db"))
        self.addCleanup(self.database.engine.dispose)
        Base.metadata.create_all(self.database.engine)
        self.ws = ResearchWorker(self.database, self.root / "app", {"sregym": self.gym})
        self.ws.start()
        state = self.ws.state()
        self.v = state["versions"][0]
        self.template = next(t for t in state["templates"] if t["method"] == "workflow")
        self.plan = dict(
            stand=1,
            version=self.v["id"],
            target="sregym-lite",
            purpose="development",
            attempts=1,
            cycles=1,
            confirm=True,
            method="workflow",
            template=self.template["id"],
        )

    def test_create_agent_versions_and_rollback(self):
        config = dict(name="Test", prompt="New agent", temperature=0, max_tokens=512)
        with self.assertRaises(Problem):
            self.ws.action("agents", dict(config, temperature=20))
        self.assertEqual(len(self.ws.state()["agents"]), 1)
        agent = self.ws.action("agents", config)
        first = self.ws.state()["versions"][0]
        self.assertEqual(first["label"], "v0")
        new = self.ws.action("versions", dict(config, parent=first["id"], max_tokens=2048))
        self.assertEqual(new["agent"], agent["id"])
        self.assertEqual(new["label"], "v1")
        self.assertEqual(first["max_tokens"], 512)
        self.assertEqual(first["sha"], new["sha"])
        self.assertEqual(self.ws.state()["versions"][1]["max_tokens"], 512)

    def test_approval_scope_and_validation(self):
        for changes in (
            dict(confirm=False),
            dict(cycles=0),
            dict(cycles=6),
            dict(target="--help"),
            dict(cycles=2, template=333),
            dict(stand=2),
            dict(cycles=2, purpose="evaluation"),
        ):
            with self.subTest(changes=changes), self.assertRaises(Problem):
                self.ws.action("launch", dict(self.plan, **changes))
        self.assertFalse(self.ws.tick())
        job = self.ws.action("launch", dict(self.plan, purpose="evaluation"))
        with self.assertRaises(Problem):
            self.ws.action("launch", self.plan)
        self.ws.tick()
        with self.assertRaises(Problem):
            self.ws.action("optimize", dict(self.plan, runs=[job["run"]]))

    def test_chain_template_pinned_and_settings_inherited(self):
        job = self.ws.action("launch", dict(self.plan, cycles=3))
        self.ws.action("templates", dict(method="workflow", text="New", previous=self.template["id"]))
        with patch.object(optimizer, "generate", side_effect=answer) as generate:
            self.ws.tick()
            self.assertEqual(generate.call_count, 2)
            self.assertEqual(generate.call_args.args[0], self.template["text"])
        self.assertEqual(self.gym.called, ["v2", "v3", "v4"])
        state = self.ws.state()
        self.assertEqual(state["jobs"][0]["state"], "done")
        self.assertEqual(len(state["runs"]), 3)
        new, prev = state["versions"][:2]
        self.assertEqual(new["parent"], prev["id"])
        self.assertEqual(new["method"], "workflow")
        self.assertEqual(new["max_tokens"], self.v["max_tokens"])
        self.assertEqual(new["report"]["template"], self.template)
        run = self.ws.run(job["run"])
        self.assertNotIn("raw-private", json.dumps(run))
        self.assertEqual(run["summary"]["localization"], 0.75)
        self.assertEqual(run["summary"]["tokens"], 225)
        self.assertEqual(run["summary"]["e2e"], 1)

    def test_optimizer_only_creates_candidate(self):
        job = self.ws.action("launch", self.plan)
        self.ws.tick()
        args = dict(self.plan, method="prompt", template=1, runs=[job["run"]])
        self.ws.action("optimize", args)
        with patch.object(optimizer, "generate", side_effect=answer):
            self.ws.tick()
        self.assertEqual(len(self.gym.called), 1)
        state = self.ws.state()
        self.assertEqual(state["versions"][0]["label"], "v3")
        self.assertIsNone(state["versions"][0]["best"])
        with self.assertRaises(Problem):
            self.ws.action("optimize", dict(args, version=state["versions"][0]["id"]))
        with self.assertRaises(Problem):
            self.ws.action("optimize", dict(args, confirm=False))

    def test_no_retry_after_restart_or_stop(self):
        j = self.ws.action("launch", self.plan)
        self.ws.action("stop", {"job": j["id"]})
        self.assertFalse(self.ws.tick())
        self.assertEqual(self.ws.run(j["run"])["state"], "stopped")
        j = self.ws.action("launch", self.plan)
        # API restarts leave both queued and running jobs alone.
        self.assertEqual(Workspace(self.database).run(j["run"])["state"], "queued")
        from database import Experiment, Job

        with self.ws.db() as db:
            db.get(Job, j["id"]).state = "running"
            db.get(Experiment, j["run"]).state = "running"
        self.assertEqual(Workspace(self.database).run(j["run"])["state"], "running")
        recovered = ResearchWorker(self.database, self.ws.home, {"sregym": self.gym})
        recovered.start()
        self.assertFalse(recovered.tick())
        self.assertEqual(recovered.run(j["run"])["state"], "failed")
        self.assertFalse(self.gym.called)

    def test_stop_after_active_step(self):
        j = self.ws.action("launch", dict(self.plan, cycles=4))
        original = self.gym.execute

        def stop(*args):
            self.ws.action("stop", dict(job=j["id"]))
            return original(*args)

        with patch.object(self.gym, "execute", side_effect=stop), patch.object(optimizer, "generate") as gen:
            self.ws.tick()
            gen.assert_not_called()
        self.assertEqual(self.ws.run(j["run"])["state"], "done")
        self.assertEqual(self.ws.state()["jobs"][0]["state"], "stopped")

    def test_fail_closed_after_bad_optimizer_reply(self):
        self.ws.action("launch", dict(self.plan, cycles=3))
        with patch.object(optimizer, "generate", return_value=({}, {})), self.assertLogs(level="ERROR"):
            self.ws.tick()
        state = self.ws.state()
        self.assertEqual(state["jobs"][0]["state"], "failed")
        self.assertEqual(len(state["versions"]), 3)
        self.assertEqual(self.gym.called, ["v2"])
        self.assertEqual(state["runs"][0]["state"], "done")

    def test_large_source_is_balanced_without_splitting_attempts(self):
        examples = [
            dict(
                benchmark="sregym",
                problem=problem,
                attempt=i,
                counts={},
                result={},
                events=[dict(type="model_call", line=k, call=k) for k in range(1, 150)],
            )
            for problem in ("first", "second", "third")
            for i in range(20)
        ]
        payload, refs, used = executor.evidence("Base", {"traces": examples})
        self.assertLessEqual(len(payload), 180000)
        self.assertLess(len(used), len(examples))
        self.assertEqual([x["problem"] for x in used[:3]], ["first", "second", "third"])
        self.assertEqual(len(refs), 149 * len(used))

    def test_real_adapter_verifies_and_labels_collected_result(self):
        from adapters.sregym import register

        work = self.root / "7"
        work.mkdir()
        folder, code = self.gym.execute(self.v, self.plan, work, lambda *_: None)
        register(folder, self.v, self.plan, work, code, dict(image_id="sha256:test"))
        self.assertEqual(
            metrics.read_snapshot(folder / metrics.SOURCE_NAME)[2][0]["prompt_sha256"], self.v["sha"]
        )
        self.assertEqual(
            json.loads((folder / "prompt-optimization.json").read_text())["image_id"], "sha256:test"
        )
        with self.assertRaises(ValueError):
            register(folder, dict(self.v, prompt="wrong"), self.plan, work, code, {})

    def test_metric_denominators_and_tiebreak(self):
        base = dict(problem_id="incident", attempt=1, run_status="complete")
        base.update({"Diagnosis.success": "True", "Mitigation.success": "True"})
        rows = [
            metrics.scenario(self.root, r)
            for r in (
                base,
                dict(base, deploy_failed="True"),
                dict(base, run_status="incomplete"),
                dict(problem_id="incident", attempt=4),
            )
        ]
        rows[0]["tokens"] = 100
        summary = metrics.summarize(rows)
        self.assertEqual([summary[k] for k in ("e2e", "excluded", "unknown", "avg_tokens")], [0.5, 1, 1, 100])
        self.assertIsNone(summary["localization"])

        def trial(key, win, cost):
            return dict(
                id=key, state="done", summary=metrics.summarize([dict(rows[0], success=win, tokens=cost)])
            )

        runs = [trial(1, True, 30), trial(2, True, 15), trial(3, False, 2), trial(4, True, None)]
        self.assertEqual(metrics.best(runs)["id"], 2)


if __name__ == "__main__":
    unittest.main()
