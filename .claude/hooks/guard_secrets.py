#!/usr/bin/env python3
"""Keep secret files out of every Claude and Codex session.

exceptions_flutter is a public package with no runtime config, so the
secrets are whatever a checkout could hold by accident: .env files, private
keys and certificates, signing keystores and Firebase/Google service config.
Code and tests never need their contents in a session.

  (no args)  PreToolUse hook (Claude and Codex share the payload shape).
             Exit 2 blocks the call. Checks Bash commands, Read/Grep/Glob
             paths, Write/Edit content, and Codex's apply_patch.
  --key-dirs [DIR]  Print every secret file path found in DIR's checkout and
             the main one (paths only), for codex.sh's sandbox denies.
  --post     PostToolUse hook. Exit 2 when a tool's output holds a private
             key. It cannot un-show the output; it tells the session to stop
             and report.

The guard stops accidents, not a determined session.
"""

import glob
import json
import os
import re
import subprocess
import sys

NAMES = (
    r"\.env(?!\.(?:example|template|templete|sample)(?=$|[\s'\"`);|&>]))(?:\.[\w.-]+)?"
    r"|key\.properties|google-services\.json|GoogleService-Info\.plist|service-account[\w.-]*\.json"
    r"|[^/\s'\"]*\.(?:pem|private|key|p12|pfx|jks|keystore)"
)
# A path or command word that reaches a secret file. Templates and examples
# are committed and fine.
SECRET_PATH = re.compile(r"(?:^|[/\s'\"=])(?:" + NAMES + r")(?=$|[\s'\"`);|&>])")
ENV_DUMP = re.compile(r"(?:^|[;&|(`]\s*)(?:printenv|env|set|export\s+-p|declare\s+-x)\s*(?=$|[;&|)`])")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
SELF = re.compile(r"/\.claude/hooks/guard_secrets(?:_test)?\.py$")
SKIP_DIRS = {".git", ".dart_tool", "build", "coverage", ".worktrees"}


def block(reason):
    print(f"BLOCKED by .claude/hooks/guard_secrets.py: {reason}", file=sys.stderr)
    sys.exit(2)


def repo_roots(project=None):
    """This checkout and the main one (worktrees share its untracked files' home)."""
    project = project or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    roots = {project}
    try:
        common = subprocess.run(
            ["git", "-C", project, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        roots.add(os.path.dirname(common))
    except (OSError, subprocess.CalledProcessError):
        pass
    return roots


def check_text(text, what):
    if PRIVATE_KEY.search(text):
        block(f"{what} holds a private key.")


def check_path(path):
    if SECRET_PATH.search(" " + str(path)):
        block("that reaches a secret file (.env*, *.pem, *.key, *.private, keystores, service config...). Read the committed *.example / *.template instead.")


def check_command(command):
    if SECRET_PATH.search(command):
        block("the command reaches a secret file. Use the committed templates.")
    if ENV_DUMP.search(command):
        block("dumping the environment prints secrets. Read one named, non-secret variable instead.")


PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$")


def patch_files(patch):
    """(path, added text) per file of a Codex apply_patch envelope."""
    files, path = {}, None
    for line in patch.splitlines():
        match = PATCH_FILE.match(line)
        if match:
            path = (match.group(1) or match.group(2)).strip()
            files.setdefault(path, [])
        elif path is not None and line.startswith("+"):
            files[path].append(line[1:])
    return [(p, "\n".join(lines)) for p, lines in files.items()]


def pre(event):
    tool, args = event.get("tool_name"), event.get("tool_input") or {}
    if tool in ("Bash", "apply_patch") and not (isinstance(args, dict) and isinstance(args.get("command"), str)):
        block(f"unexpected {tool} payload shape (Claude and Codex both send tool_input.command as a string); refusing to pass it unchecked.")
    if tool == "Bash":
        check_command(str(args.get("command", "")))
    elif tool == "Read":
        check_path(args.get("file_path", ""))
    elif tool in ("Grep", "Glob"):
        for key in ("path", "glob", "pattern"):
            check_path(args.get(key, "") or "")
    elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(args.get("file_path") or args.get("notebook_path") or "")
        content = "".join(str(args.get(k, "")) for k in ("content", "new_string", "new_source"))
        content += "".join(str(e.get("new_string", "")) for e in args.get("edits") or [] if isinstance(e, dict))
        check_path(path)
        if not SELF.search(path):
            check_text(content, "that content")
    elif tool == "apply_patch":  # Codex's file edits, paths relative to its cwd
        cwd = event.get("cwd") or os.getcwd()
        for path, content in patch_files(str(args.get("command", ""))):
            path = os.path.join(cwd, path)
            check_path(path)
            if not SELF.search(path):
                check_text(content, "that patch")


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


def post(event):
    text = "\n".join(strings(event.get("tool_response")))
    if PRIVATE_KEY.search(text):
        block("that output contained a private key. Do not repeat, save or send it. Stop and tell the user which tool printed it so it can be rotated.")


def deny_paths(project):
    """Every secret file in the checkout and the main one: paths, never contents."""
    for root in sorted(repo_roots(project)):
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                if SECRET_PATH.search("/" + name):
                    yield os.path.join(base, name)


def main():
    if sys.argv[1:2] == ["--key-dirs"]:  # for .claude/scripts/codex.sh's sandbox denies
        print("\n".join(deny_paths(sys.argv[2] if len(sys.argv) > 2 else None)))
        return
    raw = sys.stdin.read()
    try:
        event = json.loads(raw)
        post(event) if sys.argv[1:2] == ["--post"] else pre(event)
    except SystemExit:
        raise
    except Exception as error:  # a guard bug fails closed: it must never wave a call through
        block(f"the guard hit an internal error ({type(error).__name__}), so it cannot judge this call. Fix the guard.")


if __name__ == "__main__":
    main()
