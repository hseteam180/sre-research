"""Network-contract, credential, context and execution-budget checks."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from clients.yandex_sre.backend import YandexBackend
from clients.yandex_sre.driver import CANDIDATE_PROMPT

SETTINGS = {"AGENT_API_KEY": "test-provider-secret", "AGENT_API_BASE": "https://ai.api.cloud.yandex.net/v1"}
MODEL = "gpt://test-project/aliceai-llm/latest"


def response(status=200, text="OK"):
    result = Mock(status_code=status, ok=status < 400)
    result.json.return_value = {
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }
    return result


class BackendChecks(unittest.TestCase):
    def test_wire_system_prompt_is_stable_across_steps(self):
        session = Mock()
        session.post.return_value = response()
        backend = YandexBackend(MODEL, env=SETTINGS, session=session)
        messages = [{"role": "system", "content": CANDIDATE_PROMPT}, {"role": "user", "content": "Incident"}]
        with tempfile.TemporaryDirectory() as folder:
            for remaining in (32, 31):
                backend.complete(messages, step_dir=Path(folder))
                wire = session.post.call_args.kwargs["json"]["messages"]
                self.assertEqual([m["content"] for m in wire if m["role"] == "system"], [CANDIDATE_PROMPT])
                self.assertIn(f"{remaining} more calls", wire[-1]["content"])
        self.assertEqual(messages[-1]["content"], "Incident")

    def test_provider_contract_and_trace_redaction(self):
        session = Mock()
        session.post.return_value = response(text="test-provider-secret")
        backend = YandexBackend("openai/" + MODEL, env=SETTINGS, session=session)
        with tempfile.TemporaryDirectory() as folder:
            reply = backend.complete(
                [{"role": "user", "content": "Do not repeat test-provider-secret"}], step_dir=Path(folder)
            )
            request = session.post.call_args.kwargs
            self.assertEqual(request["headers"]["Authorization"], "Api-Key test-provider-secret")
            self.assertEqual(request["headers"]["OpenAI-Project"], "test-project")
            self.assertEqual(request["json"]["model"], MODEL)
            self.assertEqual(reply.usage["total_tokens"], 12)
            for path in Path(folder).iterdir():
                self.assertNotIn("test-provider-secret", path.read_text())
            self.assertNotIn("test-provider-secret", reply.content)

    def test_budget_stops_network_calls(self):
        session = Mock()
        backend = YandexBackend(MODEL, env={**SETTINGS, "YC_SRE_TOKEN_BUDGET": "100"}, session=session)
        with tempfile.TemporaryDirectory() as folder:
            reply = backend.complete([{"role": "user", "content": "test"}], step_dir=Path(folder))
        self.assertIn("budget", reply.error)
        session.post.assert_not_called()

    def test_context_keeps_task_diagnosis_and_latest_evidence(self):
        backend = YandexBackend(MODEL, env=SETTINGS)
        messages = [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "original task"},
            {"role": "assistant", "content": "curl /submit diagnosis: verified cause"},
        ]
        messages += [
            {"role": "user" if n % 2 else "assistant", "content": f"evidence {n}"} for n in range(30)
        ]
        kept = backend.messages_for_request(messages)
        self.assertEqual(kept[1]["content"], "original task")
        self.assertEqual(kept[-1]["content"], "evidence 29")
        self.assertTrue(any("/submit diagnosis" in m["content"] for m in kept))
        self.assertLessEqual(sum(len(m["content"]) for m in kept), backend.context_chars)

    def test_transient_retry_and_authentication_failure(self):
        session = Mock()
        session.post.side_effect = [response(429), response()]
        backend = YandexBackend(MODEL, env=SETTINGS, session=session)
        with tempfile.TemporaryDirectory() as folder, patch("clients.yandex_sre.backend.time.sleep"):
            reply = backend.complete([{"role": "user", "content": "test"}], step_dir=Path(folder))
        self.assertIsNone(reply.error)
        self.assertEqual(backend.calls, 2)
        session.post.side_effect = None
        session.post.return_value = response(401)
        with tempfile.TemporaryDirectory() as folder:
            reply = backend.complete([{"role": "user", "content": "test"}], step_dir=Path(folder))
        self.assertEqual(reply.error, "provider_http_401")

    @unittest.skipUnless(os.name == "posix", "Requires the Linux agent shell")
    def test_shell_has_no_model_key_and_retains_kubernetes_path(self):
        from clients.yandex_sre.cluster_worker import safe_run_command

        with patch.dict(
            os.environ, {"AGENT_API_KEY": "test-provider-secret", "KUBECONFIG": "/test/kubeconfig"}
        ):
            result = safe_run_command(
                'python3 -c \'import os,json; print(json.dumps({"has_key":"AGENT_API_KEY" in os.environ,"kubeconfig":os.getenv("KUBECONFIG")}))\'',
                10,
            )
        observed = json.loads(result.stdout)
        self.assertFalse(observed["has_key"])
        self.assertEqual(observed["kubeconfig"], "/test/kubeconfig")

    @unittest.skipUnless(os.name == "posix", "Requires POSIX process groups")
    def test_command_timeout_is_bounded(self):
        from clients.yandex_sre.cluster_worker import safe_run_command

        result = safe_run_command("sleep 5", 0.1)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.exit_code, 124)
        self.assertLess(result.duration_s, 3)

    def test_provider_filter_stops_without_repeating_the_request(self):
        session = Mock()
        blocked = response(text="Filtered response")
        blocked.json.return_value["choices"][0]["finish_reason"] = "content_filter"
        session.post.return_value = blocked
        backend = YandexBackend(MODEL, env=SETTINGS, session=session)
        with tempfile.TemporaryDirectory() as folder:
            first = backend.complete([{"role": "user", "content": "test"}], step_dir=Path(folder) / "one")
            second = backend.complete([{"role": "user", "content": "test"}], step_dir=Path(folder) / "two")
        self.assertEqual(first.error, "provider_content_filter")
        self.assertEqual(second.error, "provider_content_filter")
        self.assertEqual(session.post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
