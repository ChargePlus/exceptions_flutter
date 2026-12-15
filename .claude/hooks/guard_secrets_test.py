"""Tests for guard_secrets.py. Run: python3 .claude/hooks/guard_secrets_test.py

Every test runs against a throwaway git repo holding EMPTY fake secret files.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard_secrets.py")
KEY = "-----BEGIN " + "PRIVATE KEY-----"


class GuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = cls.tmp.name
        subprocess.run(["git", "init", "-q", cls.repo], check=True)
        for name in (".env", ".env.production.local", "tls.pem", "a.private", ".env.example"):
            open(os.path.join(cls.repo, name), "w").close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_guard(self, event, *args):
        return subprocess.run(
            [sys.executable, GUARD, *args], input=json.dumps(event), capture_output=True, text=True,
            cwd=self.repo, env=dict(os.environ, CLAUDE_PROJECT_DIR=self.repo),
        )

    def tool(self, name, **args):
        return self.run_guard({"tool_name": name, "tool_input": args}).returncode

    def test_secret_paths_blocked(self):
        for path in (".env", ".env.production.local", ".env.local", "a/b/server.pem", "x.private",
                     "android/key.properties", "android/app/google-services.json", "up.jks"):
            self.assertEqual(self.tool("Read", file_path=path), 2, path)
            self.assertEqual(self.tool("Bash", command=f"cat {path}"), 2, path)

    def test_templates_allowed(self):
        for path in (".env.example", ".env.template", ".env.templete", ".env.sample", "lib/src/service_exception.dart"):
            self.assertEqual(self.tool("Read", file_path=path), 0, path)
        self.assertEqual(self.tool("Bash", command="cat .env.example"), 0)

    def test_env_dump_blocked(self):
        for cmd in ("env", "printenv", "ls; env", "export -p"):
            self.assertEqual(self.tool("Bash", command=cmd), 2, cmd)
        self.assertEqual(self.tool("Bash", command="dart format lib"), 0)

    def test_private_key_content_blocked(self):
        self.assertEqual(self.tool("Write", file_path="a.txt", content=KEY), 2)
        self.assertEqual(self.tool("Edit", file_path="a.txt", new_string="x"), 0)

    def test_apply_patch(self):
        patch = "*** Begin Patch\n*** Add File: {}\n+hi\n*** End Patch"
        event = lambda p: {"tool_name": "apply_patch", "cwd": self.repo, "tool_input": {"command": patch.format(p)}}
        self.assertEqual(self.run_guard(event(".env.production.local")).returncode, 2)
        self.assertEqual(self.run_guard(event("lib/a.dart")).returncode, 0)

    def test_unexpected_shapes_fail_closed(self):
        for odd in ({"tool_name": "Bash", "tool_input": {"command": ["ls"]}}, {"tool_name": "Bash", "tool_input": "ls"}):
            self.assertEqual(self.run_guard(odd).returncode, 2, odd)
        out = subprocess.run([sys.executable, GUARD], input="not json", capture_output=True, text=True)
        self.assertEqual(out.returncode, 2)

    def test_post_output(self):
        post = lambda r: self.run_guard({"tool_name": "Bash", "tool_response": r}, "--post").returncode
        self.assertEqual(post({"stdout": "ok"}), 0)
        self.assertEqual(post({"stdout": KEY}), 2)

    def test_key_dirs_lists_paths_only(self):
        out = self.run_guard({}, "--key-dirs", self.repo).stdout.split("\n")
        names = {os.path.basename(p) for p in out if p}
        self.assertTrue({".env", ".env.production.local", "tls.pem", "a.private"} <= names)
        self.assertNotIn(".env.example", names)


if __name__ == "__main__":
    unittest.main()
