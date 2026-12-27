"""Versioned Runner transport. Only the operator can register SSH aliases."""

import base64
import json
import os
import re
import subprocess
import tarfile
import uuid
from pathlib import Path, PurePosixPath

from database import Problem
from metrics import verify_version
from providers.process import transport_environment
from providers.yandex import resolve
from server import AGENT, SOURCE_NAME, read_snapshot
from storage.archive import NATIVE, hashes
from storage.labels import json_file, label_csv

SERVICE = ".local/share/sre-research/stand/runner/service.py"


def unpack(archive, work, native):
    if not NATIVE.fullmatch(native):
        raise ValueError("Invalid native ID")
    # No links, absolute names, device nodes or writing over local configuration.
    with tarfile.open(archive, mode="r:gz") as tar:
        seen = set()
        total = 0
        for member in tar:
            path = PurePosixPath(member.name)
            total += member.size
            if (
                not path.parts
                or path in seen
                or ".." in path.parts
                or path.is_absolute()
                or not (path.parts[0] == native or path.as_posix() == "driver.log")
                or not (member.isdir() or member.isfile())
                or total > 2_000_000_000
                or len(seen) > 100000
            ):
                raise ValueError("Unsafe runner archive")
            seen.add(path)
            dest = work / path
            if dest.resolve() != dest:
                raise ValueError("Link in destination")
            if member.isdir():
                dest.mkdir(mode=0o700, parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with dest.open("xb") as out, tar.extractfile(member) as inp:
                    import shutil

                    shutil.copyfileobj(inp, out)
    return work / native


def receive_progress(root, progress):
    root.mkdir(exist_ok=True, mode=0o700)
    for name, mtime, content in progress:
        if not re.fullmatch(
            r"yandex_sre/[\w-]+/(?:[\w-]+_results\.csv|phases_attempt\d+\.jsonl|run_\d+/mini_sre_results_[\w.-]+\.json)",
            name,
        ):
            raise ValueError("Invalid progress file")
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(base64.b64decode(content, validate=True))
        os.utime(dest, ns=(mtime, mtime))


def register(folder, version, plan, work, code, meta):
    rows = read_snapshot(folder / SOURCE_NAME)[2]
    verify_version(folder, version, rows)
    labels = dict(
        optimization_tag=version["method"],
        prompt_version=version["label"],
        prompt_sha256=version["sha"],
        research_agent=str(version["agent"]),
        research_version=str(version["id"]),
        research_run=work.name,
    )
    for path in [folder / SOURCE_NAME, *(folder / AGENT).glob("*/*_results.csv")]:
        if path.resolve() != path:
            raise Problem("Недопустимый путь к CSV")
        label_csv(path, labels)
    meta.update(labels, native_run=folder.name, driver_exit_code=code)
    json_file(folder / "prompt-optimization.json", meta)
    json_file(work / "experiment.json", meta)


class SREGym:
    def __init__(self, alias="local"):
        if not isinstance(alias, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", alias):
            raise Problem("Нужен доверенный профиль SSH")
        self.ssh = (
            []
            if alias == "local"
            else [
                "ssh",
                "-T",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=8",
                "-o",
                "ServerAliveInterval=20",
                "-o",
                "ServerAliveCountMax=3",
                alias,
            ]
        )
        self.command = self.ssh + ["python3", "-B", SERVICE if self.ssh else str(Path.home() / SERVICE)]
        self.info = dict(transport="SSH" if self.ssh else "local", profile=alias, type="SREGym")
        self.problems = []
        self.dataset_version = None
        self.refresh()

    def refresh(self):
        try:
            caps = self.call("capabilities")
            self.dataset_version = caps.pop("dataset_version")
            self.problems = caps.pop("problems")
            if caps["protocol"] != 1 or len(set(self.problems)) != 17:
                raise ValueError()
            self.info.update(caps, online=True)
        except (Problem, KeyError, ValueError, OSError, subprocess.SubprocessError):
            self.problems = []
            self.info.update(online=False)

    def call(self, op, execution=None, **params):
        payload = json.dumps(dict(protocol=1, op=op, execution=execution, **params)).encode() + b"\n"
        try:
            data = subprocess.check_output(
                self.command,
                input=payload,
                timeout=60,
                env=transport_environment(),
                stderr=subprocess.DEVNULL,
            )
            return json.loads(data)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise Problem("Runner не подтвердил операцию " + op) from None

    def send_image(self, image):
        if not self.ssh:
            return
        with subprocess.Popen(
            ["docker", "image", "save", image],
            stdout=subprocess.PIPE,
            env=transport_environment(),
            stderr=subprocess.DEVNULL,
        ) as src:
            try:
                subprocess.run(
                    self.ssh + ["docker", "image", "load", "--quiet"],
                    stdin=src.stdout,
                    timeout=600,
                    stdout=subprocess.DEVNULL,
                    env=transport_environment(),
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
            finally:
                src.stdout.close()
            if src.wait(timeout=30):
                raise Problem("Ошибка отправки образа")

    def execute(self, version, plan, work, progress):
        from executor import prepare_image

        if plan["dataset_version"] != self.dataset_version or not self.problems:
            raise Problem("Стенд или набор изменился")
        info = plan["configuration"]["stand"]
        if info["cluster_id"] != self.info["cluster_id"] or info["upstream"] != self.info["upstream"]:
            raise Problem("Изменился идентификатор кластера или версия SREGym")
        config = plan["configuration"]["values"]
        credentials = resolve(config)
        _, image = prepare_image(version)
        self.send_image(image)
        execution = uuid.uuid4().hex
        meta = dict(
            plan,
            image_id=image,
            execution=execution,
            version=version["id"],
            model=version["model"],
            temperature=version["temperature"],
            max_tokens=version["max_tokens"],
        )
        json_file(work / "experiment.json", meta)
        (work / "system-prompt.txt").write_text(version["prompt"])
        from runner.contract import parameters

        params = dict(
            image=image,
            dataset_version=self.dataset_version,
            cluster_id=info["cluster_id"],
            target=plan["target"],
            attempts=plan["attempts"],
            config=parameters(config),
        )
        self.call("prepare", execution, plan=params)
        with (
            (work / "outcome.json").open("xb") as stream,
            subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=stream,
                env=transport_environment(),
                stderr=subprocess.DEVNULL,
            ) as process,
        ):
            process.stdin.write(
                json.dumps(dict(protocol=1, execution=execution, op="run", auth=credentials)).encode() + b"\n"
            )
            process.stdin.close()
            progress("running", None)
            while process.poll() is None:
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    try:
                        partial = self.call("status", execution)
                        if partial.get("progress"):
                            receive_progress(work / "progress", partial["progress"])
                            progress("running", work / "progress")
                    except (OSError, ValueError, Problem):
                        continue
        outcome = self.call("status", execution)
        if outcome["state"] != "finished":
            raise Problem("Нет подтверждённого итога Runner. Повторный запуск заблокирован.")
        target = work / "transfer.tar.gz"
        with target.open("xb") as out:
            subprocess.run(
                self.command,
                input=json.dumps(dict(protocol=1, op="collect", execution=execution)).encode() + b"\n",
                stdout=out,
                env=transport_environment(),
                stderr=subprocess.DEVNULL,
                timeout=600,
                check=True,
            )
        folder = unpack(target, work, outcome["native"])
        if hashes(folder) != outcome["manifest"]:
            raise Problem("Контрольные суммы файлов Runner не совпали")
        register(folder, version, plan, work, outcome["exit"], meta)
        return folder, outcome["exit"]

    def acknowledge(self, work, checksum):
        execution = json.loads((work / "experiment.json").read_text())["execution"]
        self.call("cleanup", execution, receipt=checksum)
