"""A bounded Chat Completions backend; credentials never enter saved traces."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from clients.mini_sre.backends import Reply, parse_api_usage
from clients.yandex_sre.driver import WORKER_CONFIG, system_message


def normalize_model(model: str) -> str:
    return model.removeprefix("openai/")


class YandexBackend:
    name = "yandex-ai-studio"

    def __init__(self, model: str, reasoning_effort=None, *, env=None, session=None):
        source = os.environ if env is None else env
        self.model = normalize_model(model)
        uri = urlsplit(self.model)
        if uri.scheme != "gpt" or not uri.netloc or not uri.path.strip("/"):
            raise ValueError("Expected a gpt://project/model identifier")
        self.project = uri.netloc
        self.api_key = source.get("AGENT_API_KEY", "")
        self.base_url = source.get("AGENT_API_BASE", "").rstrip("/")
        endpoint = urlsplit(self.base_url)
        if not self.api_key or endpoint.scheme != "https" or not endpoint.hostname:
            raise ValueError("AI Studio credentials or HTTPS endpoint are missing")
        if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise ValueError("Endpoint must not contain credentials, query parameters, or fragments")
        self.max_tokens = int(WORKER_CONFIG.get("max_tokens", source.get("YC_SRE_MAX_OUTPUT_TOKENS", "4096")))
        self.temperature = WORKER_CONFIG.get("temperature", 0.1)
        self.max_calls = int(source.get("YC_SRE_MAX_MODEL_CALLS", "32"))
        self.token_budget = int(source.get("YC_SRE_TOKEN_BUDGET", "120000"))
        self.context_chars = int(source.get("YC_SRE_CONTEXT_CHARS", "24000"))
        self.timeout_s = int(source.get("YC_SRE_REQUEST_TIMEOUT", "120"))
        if (
            min(self.max_tokens, self.max_calls, self.token_budget, self.timeout_s) <= 0
            or self.context_chars < 8000
        ):
            raise ValueError("Invalid candidate budget configuration")
        self.retries = int(source.get("YC_SRE_RETRIES", "2"))
        self.calls = 0
        self.spent_tokens = 0
        self.budget_exhausted_reason: str | None = None
        self.provider_stop_reason: str | None = None
        self.session = session or requests.Session()

    @staticmethod
    def system_message(text: str) -> dict:
        return {"role": "system", "content": text}

    def version(self) -> str:
        return "yc-sre/0.4; requests/" + requests.__version__

    def redact(self, text: str) -> str:
        text = str(text).replace(self.api_key, "<api-key-masked>")
        text = re.sub(r'(?i)(Bearer|Api-Key)\s+[^\s"\']+', r"\1 <masked>", text)
        return text

    def messages_for_request(self, messages: list[dict]) -> list[dict]:
        cleaned = [system_message()]
        for message in messages:
            if message["role"] == "system":
                continue
            text = self.redact(message.get("content") or "")
            if len(text) > 12000:
                text = text[:5500] + "\n[Middle omitted by the candidate context budget]\n" + text[-5500:]
            cleaned.append({"role": message["role"], "content": text})
        if len(cleaned) <= 2:
            return cleaned
        anchors = cleaned[:2]
        remaining = self.context_chars - sum(len(m["content"]) for m in anchors)
        recent: list[dict] = []
        for message in reversed(cleaned[2:]):
            if len(recent) >= 12 or len(message["content"]) > remaining:
                break
            recent.append(message)
            remaining -= len(message["content"])
        # Keep the submitted diagnosis available to mitigation, even after a long investigation.
        retained = {id(m) for m in recent}
        for message in reversed(cleaned[2:]):
            if (
                message["role"] == "assistant"
                and "/submit" in message["content"]
                and "diagnosis" in message["content"]
            ):
                if id(message) not in retained and len(message["content"]) <= remaining:
                    anchors.append(message)
                break
        return anchors + list(reversed(recent))

    def complete(self, messages: list[dict], *, step_dir: Path) -> Reply:
        started = time.monotonic()
        if self.provider_stop_reason:
            return Reply(error=self.provider_stop_reason, finish_reason="content_filter")
        payload_messages = self.messages_for_request(messages)
        remaining_tokens = self.token_budget - self.spent_tokens
        remaining_calls = self.max_calls - self.calls
        notice = (
            f"\nProvider budget: at most {remaining_calls} more calls and {remaining_tokens} reported tokens remain. "
            "When the stage command budget ends, submit the current stage even if unresolved; "
            "state uncertainty or lack of recovery honestly. Never invent evidence or success."
        )
        if remaining_tokens < self.token_budget * 0.4 or remaining_calls <= 3:
            notice += " Budget is closing: make your next action the current-stage submission."
        # Budgets vary by step. Keep the system instruction byte-identical across stands.
        for message in reversed(payload_messages):
            if message["role"] == "user":
                message["content"] += notice
                break
        else:
            payload_messages.append({"role": "user", "content": notice.strip()})
        # UTF-8 bytes are a conservative input-token bound for the pre-request limit.
        reserve = sum(len(m["content"].encode()) + 64 for m in payload_messages) + self.max_tokens
        if self.calls >= self.max_calls or self.spent_tokens + reserve > self.token_budget:
            self.budget_exhausted_reason = "candidate_resource_budget_no_submission"
            return Reply(error="candidate_model_or_token_budget_exhausted")
        payload = {
            "model": self.model,
            "messages": payload_messages,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }
        step_dir.mkdir(parents=True, exist_ok=True)
        (step_dir / "request.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        for attempt in range(self.retries + 1):
            if self.calls >= self.max_calls:
                self.budget_exhausted_reason = "candidate_model_call_budget_no_submission"
                return Reply(error="candidate_model_call_budget_exhausted")
            self.calls += 1
            try:
                response = self.session.post(
                    self.base_url + "/chat/completions",
                    headers={"Authorization": "Api-Key " + self.api_key, "OpenAI-Project": self.project},
                    json=payload,
                    timeout=(10, self.timeout_s),
                    allow_redirects=False,
                )
            except requests.RequestException as error:
                if attempt < self.retries:
                    time.sleep(2**attempt)
                    continue
                return Reply(
                    error="provider_transport_" + type(error).__name__, latency_s=time.monotonic() - started
                )
            if response.status_code in (429, 500, 502, 503, 504) and attempt < self.retries:
                response.close()
                time.sleep(2**attempt)
                continue
            if not response.ok or 300 <= response.status_code < 400:
                status = response.status_code
                response.close()
                return Reply(error=f"provider_http_{status}", latency_s=time.monotonic() - started)
            try:
                data = response.json()
                choice = data["choices"][0]
                text = self.redact(choice["message"].get("content") or "")
                usage = parse_api_usage(data.get("usage"))
            except (KeyError, IndexError, ValueError, TypeError):
                return Reply(error="provider_invalid_response", latency_s=time.monotonic() - started)
            finally:
                response.close()
            measured = usage.get("total_tokens")
            self.spent_tokens += measured if isinstance(measured, int) else reserve
            safe_response = self.redact(json.dumps(data, ensure_ascii=False))
            (step_dir / "response.json").write_text(safe_response + "\n")
            (step_dir / "budget.json").write_text(
                json.dumps(
                    {
                        "model_calls": self.calls,
                        "tokens_spent": self.spent_tokens,
                        "token_limit": self.token_budget,
                    }
                )
                + "\n"
            )
            if choice.get("finish_reason") == "content_filter":
                self.provider_stop_reason = "provider_content_filter"
                return Reply(
                    error=self.provider_stop_reason,
                    usage=usage,
                    finish_reason="content_filter",
                    latency_s=time.monotonic() - started,
                )
            return Reply(
                content=text,
                usage=usage,
                finish_reason=choice.get("finish_reason"),
                latency_s=time.monotonic() - started,
            )
        return Reply(error="provider_retries_exhausted")
