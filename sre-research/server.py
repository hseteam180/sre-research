#!/usr/bin/env python3
"""Read-only HTTP viewer for SRE research CSV results. Standard library only."""

import argparse
import ast
import csv
import io
import json
import logging
import re
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_CSV_BYTES = 32 * 1024 * 1024
SOURCE_NAME = "yandex_sre_ALL_results.csv"
AGENT = SOURCE_NAME.removesuffix("_ALL_results.csv")
PLANS = Path(__file__).resolve().parent / "plans"
PHASES = {
    "fix_kubernetes": "Подготовка кластера",
    "undeploy_leftovers": "Очистка окружения",
    "deploy": "Развёртывание приложения",
    "inject_fault": "Воспроизведение сбоя",
    "stage:diagnosis": "Диагностика",
    "evaluate:diagnosis": "Оценка диагностики",
    "stage:mitigation": "Исправление сбоя",
    "evaluate:mitigation": "Проверка исправления",
    "recover_fault": "Восстановление",
    "cleanup": "Очистка окружения",
    "undeploy": "Удаление приложения",
}
STATIC_DIR = Path(__file__).resolve().parent / "public"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def iso_time(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def run_plan(name):
    """Optional operator metadata, kept outside the benchmark's output directory."""
    try:
        plan = json.loads((PLANS / (name + ".json")).read_text())
        total = int(plan["total"])
        if not 0 < total <= 100000:
            return None, None
    except (OSError, ValueError, TypeError, KeyError):
        return None, None
    try:
        # Match both the launcher PID and its creation time to prevent PID reuse.
        fields = Path("/proc", str(int(plan["pid"])), "stat").read_text().rsplit(")", 1)[1].split()
        return total, fields[0] != "Z" and int(fields[19]) == int(plan["start_ticks"])
    except (FileNotFoundError, ProcessLookupError):
        return total, False
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return total, None


def progress_files(folder):
    """Only native per-problem outputs. Never follow links or inspect agent logs."""
    base = folder / AGENT
    if folder.is_symlink() or base.is_symlink() or not base.is_dir():
        return
    for problem in base.iterdir():
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", problem.name)
            or problem.is_symlink()
            or not problem.is_dir()
        ):
            continue
        csv_name = f"{problem.name}_{AGENT}_results.csv"
        for path in problem.iterdir():
            if not (
                path.name in (csv_name, "_running_" + csv_name)
                or re.fullmatch(r"phases_attempt[0-9]+\.jsonl", path.name)
            ):
                continue
            try:
                if not path.is_symlink() and path.is_file():
                    yield path.stat().st_mtime_ns, path
            except OSError:
                continue  # The writer can atomically rename a CSV during discovery.


def find_datasets(root):
    """Prefer the final CSV as soon as the benchmark publishes it."""
    found = []
    for candidate in [root / SOURCE_NAME, *root.glob("*/" + SOURCE_NAME)]:
        try:
            path = candidate.resolve(strict=True)
            path.relative_to(root)
            if not path.is_file() or path != candidate:
                continue
            stat = path.stat()
            name = "root" if candidate.parent == root else candidate.parent.name
            found.append(
                {
                    "id": name,
                    "modified_at": iso_time(stat.st_mtime),
                    "modified_ns": stat.st_mtime_ns,
                    "bytes": stat.st_size,
                    "path": path,
                }
            )
        except (OSError, ValueError):
            continue
    finished = {item["id"] for item in found}
    for folder in root.iterdir():
        name = folder.name
        if name in finished or not re.fullmatch(r"[0-9]{4}_[0-9]{4}(?:_[0-9]+)?", name):
            continue
        try:
            files = sorted(progress_files(folder), reverse=True)
        except OSError:
            continue
        if not files:
            continue
        modified = files[0][0]
        total, running = run_plan(name)
        age = time.time() - modified / 1e9
        if total is None and age > 86400:
            continue  # Old abandoned directories aren't current runs.
        if running is None:
            state = "pending" if age < 2700 else "stale"
        else:
            state = "running" if running else "stopped"
        found.append(
            {
                "id": name,
                "modified_at": iso_time(modified / 1e9),
                "modified_ns": modified,
                "partial": True,
                "state": state,
                "total": total,
                "files": files,
            }
        )
    found.sort(key=lambda item: (item["modified_ns"], item["id"]), reverse=True)
    return found


def public_dataset(dataset):
    return {
        key: dataset[key]
        for key in ("id", "modified_at", "bytes", "partial", "state", "total")
        if key in dataset
    }


def read_snapshot(path):
    for _ in range(2):
        before = path.stat()
        if before.st_size > MAX_CSV_BYTES:
            raise ValueError("CSV превышает допустимый размер 32 МБ")
        blob = path.read_bytes()
        after = path.stat()
        if (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size):
            text = blob.decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
            columns = reader.fieldnames or []
            if not columns or len(columns) != len(set(columns)) or any(not c for c in columns):
                raise ValueError("Некорректный заголовок CSV")
            rows = list(reader)
            if any(None in row or any(v is None for v in row.values()) for row in rows):
                raise ValueError("Неполная запись CSV; возможно, прогон ещё записывает результат")
            return blob, columns, rows, after
    raise ValueError("CSV изменяется; повторите обновление через несколько секунд")


def partial_snapshot(files):
    # Each per-problem CSV contains ALL previous attempts. Never concatenate them.
    columns, rows = [], []
    for _, path in files:
        if path.suffix != ".csv":
            continue
        try:
            blob, fields, records, _ = read_snapshot(path)
            if records and blob.endswith((b"\n", b"\r")):
                columns, rows = fields, records
                break
        except (OSError, ValueError, csv.Error):
            continue
    current = None
    for _, path in files:
        if path.suffix != ".jsonl":
            continue
        try:
            # Read a bounded tail, tolerating the last line still being written.
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 32768))
                lines = stream.read(32768).splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict) or event.get("event") not in ("start", "end"):
                continue
            problem = path.parent.name
            attempt = path.stem.removeprefix("phases_attempt")
            if any(row.get("problem_id") == problem and row.get("attempt") == attempt for row in rows):
                return columns, rows, None
            phase = PHASES.get(str(event.get("phase")), "Выполнение сценария")
            current = {
                "problem": problem,
                "attempt": attempt,
                "stage": phase if event["event"] == "start" else "Завершён этап «" + phase + "»",
            }
            break
        break
    return columns, rows, current


def structured(value, expected):
    if not value or len(value) > 250_000:
        return [] if expected is list else {}
    try:
        result = json.loads(value)
    except (ValueError, TypeError):
        try:
            result = ast.literal_eval(value)
        except (ValueError, SyntaxError, RecursionError, MemoryError):
            return [] if expected is list else {}
    return result if isinstance(result, expected) else ([] if expected is list else {})


class Handler(BaseHTTPRequestHandler):
    server_version = "SREResearch/1.0"
    sys_version = ""

    def send_content(self, code, body, content_type, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        )
        if filename:
            self.send_header("Content-Disposition", 'attachment; filename="' + filename + '"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, code, value):
        self.send_content(
            code, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8"
        )

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        request = urlsplit(self.path)
        try:
            if request.path in STATIC:
                filename, mime = STATIC[request.path]
                return self.send_content(200, (STATIC_DIR / filename).read_bytes(), mime)
            if request.path == "/healthz":
                return self.send_json(200, {"status": "ok"})
            datasets = find_datasets(self.server.results_root)
            if request.path == "/api/datasets":
                return self.send_json(200, {"datasets": [public_dataset(d) for d in datasets]})
            if request.path not in ("/api/results", "/api/results.csv"):
                return self.send_json(404, {"error": "Страница не найдена"})
            requested = parse_qs(request.query).get("dataset", [None])[0]
            if requested is None and datasets:
                selected = datasets[0]
            else:
                selected = next((d for d in datasets if d["id"] == requested), None)
            if selected is None:
                return self.send_json(404, {"error": "Набор результатов не найден"})
            current = None
            if selected.get("partial"):
                if request.path == "/api/results.csv":
                    return self.send_json(409, {"error": "Итоговый CSV ещё не сформирован"})
                columns, rows, current = partial_snapshot(selected["files"])
            else:
                blob, columns, rows, stat = read_snapshot(selected["path"])
                selected = {**selected, "modified_at": iso_time(stat.st_mtime), "bytes": stat.st_size}
                if request.path == "/api/results.csv":
                    return self.send_content(200, blob, "text/csv; charset=utf-8", "sre-results.csv")
            records = [
                {
                    "index": i + 1,
                    "values": row,
                    "checklist": structured(row.get("Diagnosis.checklist", ""), list),
                    "dimensions": structured(row.get("Diagnosis.dimensions", ""), dict),
                    "mitigation_detail": structured(row.get("Mitigation.detail", ""), dict),
                }
                for i, row in enumerate(rows)
            ]
            return self.send_json(
                200,
                {
                    "dataset": public_dataset(selected),
                    "columns": columns,
                    "records": records,
                    "current": current,
                    "served_at": iso_time(datetime.now().timestamp()),
                },
            )
        except (ValueError, UnicodeError, csv.Error):
            return self.send_json(
                503, {"error": "CSV пока недоступен или записан не полностью. Повторите обновление."}
            )
        except OSError:
            logging.exception("Cannot read report data")
            return self.send_json(503, {"error": "Не удалось прочитать данные на сервере"})

    def log_message(self, fmt, *args):
        # Do not log query strings or row content.
        logging.info("%s %s %s", self.client_address[0], self.command, urlsplit(self.path).path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-root", type=Path, default=Path("/opt/sregym/results"))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    root = args.results_root.resolve(strict=True)
    if not root.is_dir():
        parser.error("results-root must be a directory")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.results_root = root
    logging.info("SRE Research listening on %s:%s", args.host, args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
