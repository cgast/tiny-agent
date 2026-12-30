"""Tests for allowlist tool loading, validation, path jailing, env scrubbing, and all shipped profiles."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from tiny_agent.tools import ToolError, build_argv, load_tools, parse_tool_spec, run_tool, scrubbed_env

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestToolSpecAndProfiles(unittest.TestCase):
    def test_all_shipped_profiles_load_cleanly(self):
        profile_files = [REPO_ROOT / "commands.json"] + sorted((REPO_ROOT / "profiles").glob("*.json"))
        self.assertGreaterEqual(len(profile_files), 8)
        for pf in profile_files:
            tools = load_tools([pf])
            self.assertGreater(len(tools), 0, f"{pf} has no tools")
            for t in tools:
                schema = t.to_schema()
                self.assertEqual(schema["name"], t.name)
                # Ensure no standalone shell operators appear in shipped argv templates
                for token in t.argv:
                    self.assertNotIn(
                        token,
                        {"|", "||", "&&", ";", ">", ">>", "<"},
                        f"{pf}:{t.name} has shell operator {token!r} in argv",
                    )
                # Custom format="path" must be stripped from LLM-facing schema
                for prop in schema["parameters"]["properties"].values():
                    self.assertNotEqual(prop.get("format"), "path")

    def test_rejects_legacy_command_string(self):
        with self.assertRaises(ToolError) as ctx:
            parse_tool_spec(
                {
                    "name": "legacy",
                    "description": "old style",
                    "command": "cat {file}",
                    "parameters": {"type": "object", "properties": {"file": {"type": "string"}}},
                }
            )
        self.assertIn("legacy 'command'", str(ctx.exception))

    def test_rejects_undefined_placeholder(self):
        with self.assertRaises(ToolError):
            parse_tool_spec(
                {
                    "name": "bad",
                    "description": "missing param",
                    "argv": ["cat", "{nope}"],
                    "parameters": {"type": "object", "properties": {}},
                }
            )

    def test_merge_override_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "a.json"
            p2 = Path(tmp) / "b.json"
            p1.write_text(json.dumps([{"name": "ping", "description": "v1", "argv": ["echo", "1"]}]))
            p2.write_text(json.dumps([{"name": "ping", "description": "v2", "argv": ["echo", "2"]}]))
            tools = load_tools([p1, p2])
            self.assertEqual(len(tools), 1)
            self.assertEqual(tools[0].description, "v2")
            self.assertEqual(tools[0].argv, ("echo", "2"))


class TestValidationAndSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()
        (self.ws / "hello.txt").write_text("alpha\nbeta\nerror: boom\n")
        (self.ws / "sample.json").write_text('{"name": "tiny", "count": 3}\n')
        (self.ws / "sample.csv").write_text("a,b\n2,z\n1,y\n")
        (self.ws / "ok.py").write_text("x = 1\n# TODO: test\n")

        self.outside = Path(self.tmp.name) / "secret.txt"
        self.outside.write_text("TOP_SECRET")

    def tearDown(self):
        self.tmp.cleanup()

    def test_workspace_path_jail_blocks_traversal_and_absolute_and_symlink(self):
        tools = {t.name: t for t in load_tools([REPO_ROOT / "commands.json"])}
        read_file = tools["read_file"]

        # Relative traversal
        with self.assertRaises(ToolError):
            build_argv(read_file, {"file": "../secret.txt"}, self.ws)

        # Absolute outside workspace
        with self.assertRaises(ToolError):
            build_argv(read_file, {"file": str(self.outside)}, self.ws)

        # Symlink pointing outside workspace
        link = self.ws / "escape_link"
        link.symlink_to(self.outside)
        with self.assertRaises(ToolError):
            build_argv(read_file, {"file": "escape_link"}, self.ws)

        # Valid in-workspace file succeeds
        argv = build_argv(read_file, {"file": "hello.txt"}, self.ws)
        self.assertEqual(argv, ["cat", "--", "hello.txt"])

    def test_strict_type_and_unknown_param_validation(self):
        tools = {t.name: t for t in load_tools([REPO_ROOT / "profiles" / "text.json"])}
        head = tools["head_file"]

        # Rejects unknown parameter
        with self.assertRaises(ToolError):
            build_argv(head, {"file": "hello.txt", "extra": "x"}, self.ws)

        # Rejects bool where integer expected
        with self.assertRaises(ToolError):
            build_argv(head, {"file": "hello.txt", "lines": True}, self.ws)

        # Rejects below minimum
        with self.assertRaises(ToolError):
            build_argv(head, {"file": "hello.txt", "lines": 0}, self.ws)

        # Default value applied cleanly
        self.assertEqual(build_argv(head, {"file": "hello.txt"}, self.ws), ["head", "-n", "20", "--", "hello.txt"])

    def test_inline_placeholder_interpolation_and_execution(self):
        data_tools = {t.name: t for t in load_tools([REPO_ROOT / "profiles" / "data.json"])}
        out = run_tool(data_tools["csv_extract_column"], {"file": "sample.csv", "column": 2}, workspace=self.ws)
        self.assertEqual(out.strip().splitlines(), ["b", "z", "y"])

        jq_out = run_tool(data_tools["query_json"], {"file": "sample.json", "query": ".name"}, workspace=self.ws)
        self.assertEqual(jq_out.strip(), '"tiny"')

        log_tools = {t.name: t for t in load_tools([REPO_ROOT / "profiles" / "logs.json"])}
        err_out = run_tool(log_tools["grep_errors"], {"file": "hello.txt"}, workspace=self.ws)
        self.assertIn("error: boom", err_out)

        code_tools = {t.name: t for t in load_tools([REPO_ROOT / "profiles" / "code.json"])}
        todo_out = run_tool(code_tools["find_todos"], {}, workspace=self.ws)
        self.assertIn("TODO: test", todo_out)

        py_out = run_tool(code_tools["find_by_extension"], {"extension": "py"}, workspace=self.ws)
        self.assertIn("ok.py", py_out)

    def test_shell_metacharacters_are_literal_never_executed(self):
        tools = {t.name: t for t in load_tools([REPO_ROOT / "commands.json"])}
        out = run_tool(
            tools["search_content"],
            {"text": "; touch pwned #", "path": "hello.txt"},
            workspace=self.ws,
        )
        self.assertFalse((self.ws / "pwned").exists())
        self.assertIn("Error (exit 1)", out)

    def test_scrubbed_env_strips_secrets(self):
        env = scrubbed_env(
            {
                "PATH": "/usr/bin",
                "HOME": "/home/agent",
                "OPENAI_API_KEY": "sk-secret",
                "ANTHROPIC_API_KEY": "sk-ant-secret",
                "LLM_BASE_URL": "https://private.local",
                "CUSTOM_TOKEN": "tok",
                "AWS_SECRET_ACCESS_KEY": "aws",
            }
        )
        self.assertEqual(env, {"PATH": "/usr/bin", "HOME": "/home/agent"})

        # Verify child process cannot see OPENAI_API_KEY
        env_tool = parse_tool_spec(
            {"name": "print_env", "description": "test env", "argv": ["env"]}
        )
        old = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "sk-should-not-leak"
        try:
            out = run_tool(env_tool, {}, workspace=self.ws)
            self.assertNotIn("sk-should-not-leak", out)
            self.assertNotIn("OPENAI_API_KEY", out)
        finally:
            if old is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
