"""SREGym adapter. The web client selects registered installations, never paths or commands."""

import json
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

from database import Problem
from metrics import digest
from optimizers import optimize_prompt as optimizer
from providers.process import transport_environment

BASE = "sre-research-agent:r1"
HERE = Path(__file__).resolve().parent
PROJECT = HERE / "agents"
AGENT_FILES = PROJECT / "clients/yandex_sre"
EXPERIMENTS = HERE / "optimizers"


def prepare_image(version):
    config = {k: version[k] for k in ("prompt", "temperature", "max_tokens")}
    data = json.dumps(config, sort_keys=True, ensure_ascii=False)
    code = [AGENT_FILES / name for name in ("driver.py", "backend.py", "cluster_worker.py", "__init__.py")]

    def docker(*args, **kwargs):
        return subprocess.check_output(
            ["docker", *args],
            stderr=subprocess.PIPE,
            timeout=150,
            text=True,
            env=transport_environment(),
            **kwargs,
        )

    try:
        base_id = docker("image", "inspect", "-f", "{{.Id}}", BASE).strip()
        tag = "sre-research:" + digest(base_id + data + "".join(f.read_text() for f in code))[:32]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            for src in code:
                shutil.copyfile(src, path / src.name)
            (path / "research-version.json").write_text(data)
            (path / "Dockerfile").write_text(
                f"FROM {BASE}\nCOPY --chmod=644 driver.py backend.py cluster_worker.py __init__.py research-version.json /opt/sregym/clients/yandex_sre/\n"
            )
            docker("build", "--network=none", "--pull=false", "-q", "-t", tag, temp)
        # Check the backend's effective config, even with a conflicting kickoff env.
        check = """import sys,json
sys.path.insert(0, '/opt/sregym')
from clients.yandex_sre.backend import YandexBackend
b=YandexBackend('gpt://dry/test',env={'AGENT_API_KEY':'dry','AGENT_API_BASE':'https://example.invalid','YC_SRE_MAX_OUTPUT_TOKENS':'1'})
print(json.dumps(dict(prompt=b.messages_for_request([])[0]['content'],max_tokens=b.max_tokens,temperature=b.temperature)))"""
        actual = docker("run", "--rm", "--network=none", "--entrypoint", "python3", tag, "-c", check)
        if json.loads(actual) != config:
            raise Problem("Образ не прошёл сверку параметров версии")
        return tag, docker("image", "inspect", "-f", "{{.Id}}", tag).strip()
    except (subprocess.SubprocessError, OSError, ValueError):
        raise Problem(
            "Не удалось собрать или проверить локальный образ агента. Проверьте Docker и базовый образ."
        ) from None


def templates():
    base = optimizer.INSTRUCTION.read_text()
    specific = {
        "prompt": "Вноси точечные изменения в формулировки и приоритеты. Сохрани общий порядок работы и переходы между этапами.",
        "workflow": (
            "Перепроектируй сам процесс принятия решений внутри системного промпта. "
            "Существенно измени порядок проверок или ветвление действий там, где траектории показывают сбой. "
            "Задай наблюдаемые условия смены гипотезы, выхода из цикла, перехода к исправлению и проверки результата. "
            "Опиши в changes, как меняется путь действий на конкретных развилках. "
            "Оставь протокол этапов стенда, инструменты и лимиты неизменными. Не редактируй задачи бенчмарка."
        ),
    }
    return {k: v + "\n\n" + base for k, v in specific.items()}


def evidence(base, packet):
    """Keep complete trajectories. On overflow, balance the selection by scenario."""
    traces = packet["traces"]
    try:
        return *optimizer.model_input(base, packet), traces
    except ValueError as exc:
        if "180,000" not in str(exc):
            raise
    groups = defaultdict(list)
    for trace in traces:
        groups[(trace["benchmark"], trace["problem"])].append(trace)
    ordered = [
        group[i] for i in range(max(map(len, groups.values()))) for group in groups.values() if i < len(group)
    ]
    low, high, selected = 1, len(ordered) - 1, None
    while low <= high:
        n = (low + high) // 2
        try:
            data, refs = optimizer.model_input(base, dict(packet, traces=ordered[:n]))
        except ValueError as exc:
            if "180,000" not in str(exc):
                raise
            high = n - 1
        else:
            selected = data, refs, ordered[:n]
            low = n + 1
    if not selected:
        raise ValueError("Evidence exceeds 180,000 characters.")
    return selected


def propose(version, folders, template, generate=None, config=None):
    try:
        packet = optimizer.collect(folders, [], version["label"], version["sha"])
        payload, refs, traces = evidence(version["prompt"], packet)
    except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        if "180,000" in str(exc):
            raise Problem("Превышен размер входа оптимизатора. Выберите меньше учебных прогонов.") from None
        raise Problem(
            "Не удалось проверить трейсы, метки и версию промпта. Проверьте выбранные прогоны."
        ) from None
    try:
        model = (config or {}).get("optimizer_model", optimizer.MODEL)
        answer, usage = (generate or optimizer.generate)(
            template["text"], payload, model, config or Path.home() / ".env"
        )
        prompt, changes = optimizer.validate(answer, refs, traces)
        if prompt.decode().strip() == version["prompt"].strip():
            raise Problem("Оптимизатор вернул исходный текст. Новая версия не создана.")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError) as exc:
        status = re.fullmatch(r"AI Studio returned HTTP [0-9]{3}", str(exc))
        raise Problem(
            status[0]
            if status
            else "Проверьте доступ к AI Studio и формат ответа оптимизатора. Кандидат не прошёл проверку."
        ) from None
    sources = {
        "T" + str(i): {k: t[k] for k in ("benchmark", "run", "problem", "attempt")}
        for i, t in enumerate(traces, 1)
    }
    return prompt.decode(), dict(
        changes=changes,
        sources=sources,
        optimizer_usage=usage,
        available_traces=len(packet["traces"]),
        optimizer_model=model,
        input_sha256=digest(payload),
        template=template,
    )
