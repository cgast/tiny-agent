"""Unit tests for the Unix-first CLI (piping, JSON output, --list-tools, exit codes)."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tiny_agent.cli import main
from tiny_agent.core import AgentResult
from tiny_agent.llm import LLMError

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakePipe(io.StringIO):
    def isatty(self) -> bool:
        return False


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class TestCLI(unittest.TestCase):
    def test_list_tools_and_profile_composition(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(
                [
                    "-t",
                    str(REPO_ROOT / "profiles" / "files.json"),
                    "-t",
                    str(REPO_ROOT / "profiles" / "git.json"),
                    "--list-tools",
                ],
                stdin=_FakeTTY(),
            )
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("list_files", text)
        self.assertIn("git_status", text)

    def test_piped_stdin_with_goal_and_json_output(self):
        captured = {}

        def fake_run_agent(goal, tools, cfg, *, stdin_context=None, callbacks=None, **kwargs):
            captured["goal"] = goal
            captured["stdin"] = stdin_context
            captured["tools"] = tools
            return AgentResult(output="summary ok", completed=True, steps=1, input_tokens=12, output_tokens=5)

        out, err = io.StringIO(), io.StringIO()
        with patch("tiny_agent.cli.run_agent", side_effect=fake_run_agent):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(
                    ["--no-tools", "--json", "-q", "summarize"],
                    stdin=_FakePipe("line1\nline2\n"),
                )

        self.assertEqual(code, 0)
        self.assertEqual(captured["goal"], "summarize")
        self.assertEqual(captured["stdin"], "line1\nline2")
        self.assertEqual(captured["tools"], [])
        data = json.loads(out.getvalue())
        self.assertEqual(data["output"], "summary ok")
        self.assertTrue(data["completed"])
        self.assertEqual(err.getvalue(), "")

    def test_piped_stdin_as_only_goal(self):
        captured = {}

        def fake_run_agent(goal, tools, cfg, *, stdin_context=None, callbacks=None, **kwargs):
            captured["goal"] = goal
            captured["stdin"] = stdin_context
            return AgentResult(output="done", completed=True, steps=1)

        out, err = io.StringIO(), io.StringIO()
        with patch("tiny_agent.cli.run_agent", side_effect=fake_run_agent):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["--no-tools", "-q"], stdin=_FakePipe("hello from pipe"))

        self.assertEqual(code, 0)
        self.assertEqual(captured["goal"], "hello from pipe")
        self.assertIsNone(captured["stdin"])
        self.assertEqual(out.getvalue().strip(), "done")

    def test_exit_code_2_on_max_steps_and_1_on_llm_error(self):
        out, err = io.StringIO(), io.StringIO()
        with patch(
            "tiny_agent.cli.run_agent",
            return_value=AgentResult(output="partial", completed=False, steps=3),
        ):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["--no-tools", "-q", "task"], stdin=_FakeTTY())
        self.assertEqual(code, 2)

        out2, err2 = io.StringIO(), io.StringIO()
        with patch("tiny_agent.cli.run_agent", side_effect=LLMError("HTTP 401: invalid key")):
            with redirect_stdout(out2), redirect_stderr(err2):
                code2 = main(["--no-tools", "-q", "task"], stdin=_FakeTTY())
        self.assertEqual(code2, 1)
        self.assertIn("invalid key", err2.getvalue())


if __name__ == "__main__":
    unittest.main()
