"""Mocked HTTP tests for OpenAI-compatible and Anthropic LLM adapters."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from tiny_agent.llm import LLMError, ToolCall, chat_completion


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestLLMClient(unittest.TestCase):
    def test_openai_payload_omits_empty_tools_and_allows_local_base_url_without_key(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse(
                {
                    "choices": [{"message": {"content": "42"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                }
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = chat_completion(
                [{"role": "user", "content": "hi"}],
                [],
                provider="openai",
                model="qwen2.5:7b",
                base_url="http://localhost:11434/v1",
                api_key=None,
            )

        self.assertEqual(captured["url"], "http://localhost:11434/v1/chat/completions")
        self.assertNotIn("tools", captured["body"])
        self.assertNotIn("Authorization", captured["headers"])
        self.assertEqual(resp.text, "42")
        self.assertEqual(resp.usage.input_tokens, 10)
        self.assertEqual(resp.usage.output_tokens, 2)

    def test_openai_tool_calls_and_bad_json_args(self):
        def fake_urlopen(req, timeout=None):
            return _FakeHTTPResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {"name": "read_file", "arguments": '{"file": "a.txt"}'},
                                    },
                                    {
                                        "id": "call_2",
                                        "type": "function",
                                        "function": {"name": "read_file", "arguments": "{broken"},
                                    },
                                ],
                            }
                        }
                    ]
                }
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = chat_completion(
                [{"role": "user", "content": "read"}],
                [{"name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {}}}],
                provider="openai",
                model="gpt-4o-mini",
                api_key="sk-test",
            )

        self.assertEqual(len(resp.tool_calls), 2)
        self.assertEqual(resp.tool_calls[0].arguments, {"file": "a.txt"})
        self.assertIsNone(resp.tool_calls[0].raw_error)
        self.assertIsNotNone(resp.tool_calls[1].raw_error)

    def test_anthropic_translation_groups_tool_results_and_parses_tool_use(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse(
                {
                    "content": [
                        {"type": "text", "text": "Checking files."},
                        {"type": "tool_use", "id": "tu_3", "name": "read_file", "input": {"file": "x.py"}},
                    ],
                    "usage": {"input_tokens": 25, "output_tokens": 12},
                }
            )

        messages = [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Inspect"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    ToolCall(id="tu_1", name="a", arguments={}),
                    ToolCall(id="tu_2", name="b", arguments={}),
                ],
            },
            {"role": "tool", "tool_call_id": "tu_1", "name": "a", "content": "res1"},
            {"role": "tool", "tool_call_id": "tu_2", "name": "b", "content": "res2"},
        ]
        tools = [{"name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {}}}]

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = chat_completion(
                messages,
                tools,
                provider="anthropic",
                model="claude-sonnet-4-20250514",
                api_key="sk-ant-test",
            )

        self.assertEqual(captured["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(captured["headers"]["x-api-key"], "sk-ant-test")
        self.assertEqual(captured["body"]["system"], "Be brief.")
        self.assertEqual(captured["body"]["tools"][0]["input_schema"], tools[0]["parameters"])
        # Two consecutive tool results must be grouped into one user message
        last_msg = captured["body"]["messages"][-1]
        self.assertEqual(last_msg["role"], "user")
        self.assertEqual(len(last_msg["content"]), 2)
        self.assertEqual(last_msg["content"][0]["type"], "tool_result")
        self.assertEqual(last_msg["content"][1]["tool_use_id"], "tu_2")

        self.assertEqual(resp.text, "Checking files.")
        self.assertEqual(len(resp.tool_calls), 1)
        self.assertEqual(resp.tool_calls[0].name, "read_file")
        self.assertEqual(resp.tool_calls[0].arguments, {"file": "x.py"})
        self.assertEqual(resp.usage.input_tokens, 25)

    def test_retries_only_transient_http_errors(self):
        attempts = {"n": 0}

        def fail_401(req, timeout=None):
            attempts["n"] += 1
            raise urllib.error.HTTPError(
                req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"message":"bad key"}}')
            )

        with patch("urllib.request.urlopen", side_effect=fail_401):
            with self.assertRaises(LLMError) as ctx:
                chat_completion(
                    [{"role": "user", "content": "hi"}],
                    [],
                    provider="openai",
                    model="gpt-4o-mini",
                    api_key="bad",
                    max_retries=3,
                )
        self.assertEqual(attempts["n"], 1)  # Must NOT retry 401
        self.assertIn("bad key", str(ctx.exception))

        # Now verify 429 IS retried and succeeds
        attempts["n"] = 0

        def flaky_429(req, timeout=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limit"))
            return _FakeHTTPResponse({"choices": [{"message": {"content": "ok"}}]})

        with patch("urllib.request.urlopen", side_effect=flaky_429), patch("time.sleep"):
            resp = chat_completion(
                [{"role": "user", "content": "hi"}],
                [],
                provider="openai",
                model="gpt-4o-mini",
                api_key="ok",
                max_retries=2,
            )
        self.assertEqual(attempts["n"], 2)
        self.assertEqual(resp.text, "ok")


if __name__ == "__main__":
    unittest.main()
