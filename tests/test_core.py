"""Unit tests for the callback-driven agent loop in core.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tiny_agent.core import AgentCallbacks, AgentConfig, run_agent
from tiny_agent.llm import LLMResponse, ToolCall, Usage
from tiny_agent.tools import load_tools

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestAgentCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "notes.txt").write_text("launch-code: 777\n")
        self.tools = load_tools([REPO_ROOT / "commands.json"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_multi_step_tool_loop_and_stdin_context(self):
        seen_messages = []
        responses = iter(
            [
                LLMResponse(
                    text="Reading notes.",
                    tool_calls=[ToolCall(id="c1", name="read_file", arguments={"file": "notes.txt"})],
                    usage=Usage(10, 5),
                ),
                LLMResponse(
                    text="The code is 777.",
                    tool_calls=[],
                    usage=Usage(20, 4),
                ),
            ]
        )

        def fake_llm(messages, tools, **kwargs):
            seen_messages.append(list(messages))
            return next(responses)

        events = []
        cb = AgentCallbacks(
            on_step=lambda s, m: events.append(("step", s)),
            on_tool_call=lambda n, a: events.append(("call", n, a)),
            on_tool_result=lambda n, r: events.append(("res", n, r.strip())),
        )

        res = run_agent(
            "Find the launch code",
            self.tools,
            AgentConfig(workspace=self.ws, max_steps=5),
            stdin_context="extra piped context",
            callbacks=cb,
            llm_fn=fake_llm,
        )

        self.assertTrue(res.completed)
        self.assertEqual(res.output, "The code is 777.")
        self.assertEqual(res.steps, 2)
        self.assertEqual(res.input_tokens, 30)
        self.assertEqual(res.output_tokens, 9)
        self.assertEqual(len(res.tool_calls), 1)
        self.assertIn("<stdin>\nextra piped context\n</stdin>", seen_messages[0][1]["content"])
        self.assertIn(("res", "read_file", "launch-code: 777"), events)

    def test_unknown_tool_and_raw_error_handled_gracefully(self):
        responses = iter(
            [
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(id="c1", name="rm_rf", arguments={}),
                        ToolCall(id="c2", name="read_file", arguments={}, raw_error="Invalid JSON"),
                    ],
                ),
                LLMResponse(text="Recovered.", tool_calls=[]),
            ]
        )
        captured_tool_msgs = []

        def fake_llm(messages, tools, **kwargs):
            for m in messages:
                if m["role"] == "tool":
                    captured_tool_msgs.append(m["content"])
            return next(responses)

        res = run_agent("test recovery", self.tools, AgentConfig(workspace=self.ws), llm_fn=fake_llm)
        self.assertTrue(res.completed)
        self.assertEqual(res.output, "Recovered.")
        self.assertTrue(any("unknown tool 'rm_rf'" in m for m in captured_tool_msgs))
        self.assertTrue(any("Invalid JSON" in m for m in captured_tool_msgs))

    def test_max_steps_returns_incomplete(self):
        def endless_llm(messages, tools, **kwargs):
            return LLMResponse(
                text="",
                tool_calls=[ToolCall(id="c", name="list_files", arguments={"path": "."})],
            )

        res = run_agent("loop", self.tools, AgentConfig(workspace=self.ws, max_steps=2), llm_fn=endless_llm)
        self.assertFalse(res.completed)
        self.assertEqual(res.steps, 2)


if __name__ == "__main__":
    unittest.main()
