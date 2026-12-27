"""Verify the actual private HTTP interface; never log auth or content."""

import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx

HOME = Path.home() / ".local/share/sre-research"


def check(trial, folder, worker=False):
    sock = HOME / "data" / ("preview.sock" if trial else "studio.sock")
    counts = json.loads(
        (folder / ("preview-verified.json" if trial else "research-verified.json")).read_text()
    )["counts"]
    snapshot = (folder / "workspace.sqlite3").resolve(strict=True)
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as db:
        expected = {
            run_id: json.loads(data).get("summary")
            for run_id, data in db.execute("SELECT id, data FROM runs")
        }
    with httpx.Client(
        transport=httpx.HTTPTransport(uds=str(sock)), base_url="http://localhost", timeout=8
    ) as client:
        for i in range(40):
            try:
                health = client.get("/health").raise_for_status().json()
                if health["ready"] and health["worker_online"] == worker:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("API did not become ready")
        sock.chmod(0o600)
        assert client.get("/api/state").status_code == 401
        auth = client.post(
            "/auth/token",
            json={"username": "admin", "password": (HOME / "secure/admin-password").read_text().strip()},
        )
        client.headers["Authorization"] = "Bearer " + auth.raise_for_status().json()["access_token"]
        state = client.get("/api/state").raise_for_status().json()
        for key in ("agents", "jobs", "templates", "versions", "runs", "stands", "archives"):
            assert len(state[key]) == counts[key]
        assert state["preview"] == trial
        assert client.get("/settings.js").status_code == 200
        assert client.get("/settings").status_code == 200
        assert client.get("/versions/3").json()["parent"] == 2
        total = 0
        for r in state["runs"]:
            path = "/experiments/" + str(r["id"])
            assert client.get(path).raise_for_status().json()["version"] == r["version"]
            total += len(client.get(path + "/attempts").raise_for_status().json())
            m = client.get(path + "/metrics").raise_for_status().json()["summary"]
            assert m == r["summary"]
            original = expected.pop(r["id"])
            if original is not None:
                for key in ("e2e", "wins", "n", "total"):
                    if key in original:
                        assert m[key] == original[key]
        assert not expected
        assert total == counts["attempts"]
        if worker:
            assert len(state["engines"]["sregym"]) == 17 and state["worker"]["credentials"]["default"]
        archive_count = 0
        for archive in state["archives"]:
            items = client.get("/archives/" + archive["key"] + "/attempts").raise_for_status().json()
            if archive.get("summary") and not archive["experiment"]:
                assert len(items) == archive["summary"]["total"]
                archive_count += len(items)
        print("Unlinked archived attempts", archive_count)
        if trial:
            assert client.post("/settings", json={}).status_code == 403
        print("HTTP verified", counts, "worker", worker)


if __name__ == "__main__":
    check(sys.argv[1] == "preview", Path(sys.argv[2]), "worker" in sys.argv)
