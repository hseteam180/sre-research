import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server


class ProgressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "0101_1000"
        self.base = self.folder / server.AGENT
        self.base.mkdir(parents=True)
        self.plan = self.root / "plans"
        self.plan.mkdir()
        plans = patch.object(server, "PLANS", self.plan)
        plans.start()
        self.addCleanup(plans.stop)

    def phase(self, name, stage="stage:mitigation", attempt=1):
        p = self.base / name / f"phases_attempt{attempt}.jsonl"
        p.parent.mkdir(exist_ok=True)
        e = {"event": "start", "phase": stage, "model": "private", "unrelated": "internal"}
        p.write_text(json.dumps(e) + '\n{"incomplete"')
        return p

    def snapshot(self):
        listing = server.find_datasets(self.root)
        self.assertEqual(len(listing), 1)
        return server.partial_snapshot(listing[0]["files"])

    def test_initial_status_exposes_no_raw_events(self):
        self.phase("first")
        (self.plan / "0101_1000.json").write_text('{"total":17}')
        public = server.public_dataset(server.find_datasets(self.root)[0])
        self.assertTrue(public["partial"])
        self.assertEqual(public["total"], 17)
        self.assertNotIn("files", public)
        self.assertEqual(
            self.snapshot(), ([], [], {"problem": "first", "attempt": "1", "stage": "Исправление сбоя"})
        )

    def test_cumulative_publication_and_final_handoff(self):
        self.phase("first")
        first = self.base / "first" / f"first_{server.AGENT}_results.csv"
        first.write_text("problem_id,attempt\nfirst,1\n")
        os.utime(first, (100, 100))
        self.assertIsNone(self.snapshot()[2])
        self.phase("second", "deploy")
        second = self.base / "second" / f"_running_second_{server.AGENT}_results.csv"
        second.write_text(first.read_text() + "second,")
        self.assertEqual(len(self.snapshot()[1]), 1)
        self.assertEqual(self.snapshot()[2]["stage"], "Развёртывание приложения")
        second.write_text(first.read_text() + "second,1\n")
        _, rows, current = self.snapshot()
        self.assertEqual([r["problem_id"] for r in rows], ["first", "second"])
        self.assertIsNone(current)
        final = self.folder / server.SOURCE_NAME
        final.write_text(second.read_text())
        runs = server.find_datasets(self.root)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["path"], final)
        self.assertNotIn("partial", server.public_dataset(runs[0]))

    def test_ignores_old_or_unrelated_sources_and_links(self):
        f = self.phase("old")
        os.utime(f, (100, 100))
        (f.parent / "console.log").write_text("private")
        (f.parent / "other.csv").write_text("unrelated")
        links = {
            f.parent / "phases_attempt2.jsonl": f,
            self.base / "linked": f.parent,
            self.root / "0101_1001": self.folder,
        }
        try:
            for link, target in links.items():
                link.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            for link, target in links.items():
                if target.is_dir():
                    link.mkdir()
                else:
                    link.write_bytes(target.read_bytes())
            original = Path.is_symlink
            self.enterContext(patch.object(Path, "is_symlink", lambda path: path in links or original(path)))
        self.assertEqual(server.find_datasets(self.root), [])
        self.phase("first", "unknown_private_field")
        self.assertNotIn("private", str(self.snapshot()))

    def test_missing_launcher_never_claims_to_be_running(self):
        self.phase("test")
        (self.plan / "0101_1000.json").write_text('{"total":17,"pid":999999999,"start_ticks":1}')
        self.assertEqual(server.find_datasets(self.root)[0]["state"], "stopped")


if __name__ == "__main__":
    unittest.main()
