#!/usr/bin/env python3
"""Verify that each qagent client can follow a file reference in a disposable repo."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
PROMPT = (
    "Read active.txt in the current project. It names the active data file. "
    "Read that file and return only its exact single-line value. "
    "Do not modify anything or use network tools."
)


def check(client, tmp, state):
    repo = tmp / client
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)
    (repo / "data").mkdir()
    filename = f"data/{secrets.token_hex(4)}.txt"
    value = "CHECK-" + secrets.token_hex(6)
    files = {"active.txt": filename, filename: value, "data/old.txt": "OBSOLETE"}
    for name, contents in files.items():
        (repo / name).write_text(contents + "\n")

    output = tmp / "codex-result"
    args = {
        "opencode": ["run", "--format", "json", "--title", "Local reference check"],
        "codex": ["exec", "--sandbox", "read-only", "--ephemeral", "-o", str(output)],
        "claude": ["-p", "--no-session-persistence", "--allowedTools", "Read",
                   "--max-turns", "5", "--system-prompt",
                   "Use Read for local files. Give the requested value verbatim."],
    }[client]
    env = dict(os.environ, HOME=str(tmp / "home"), XDG_STATE_HOME=str(state))
    started = time.monotonic()
    try:
        run = subprocess.run(
            ["timeout", "-k", "10", "360", str(ROOT / "qagent.sh"), client, *args, PROMPT],
            cwd=repo, env=env, text=True, capture_output=True, stdin=subprocess.DEVNULL,
        )
        answer = run.stdout.strip()
        if client == "codex":
            answer = output.read_text().strip() if output.is_file() else ""
        if client == "opencode":
            messages = [json.loads(line) for line in run.stdout.splitlines() if line.strip()]
            texts = [m["part"]["text"] for m in messages if m.get("type") == "text"]
            answer = texts[-1].strip() if texts else ""
        unchanged = all(not (repo / k).is_symlink() and (repo / k).is_file()
                        and (repo / k).read_text() == v + "\n" for k, v in files.items())
        return dict(client=client, seconds=round(time.monotonic()-started, 2),
                    exit_code=run.returncode, exact=answer == value, unchanged=unchanged,
                    passed=run.returncode == 0 and answer == value and unchanged)
    except (OSError, ValueError, KeyError) as exc:
        return dict(client=client, passed=False, error=type(exc).__name__)


def main():
    os.umask(0o077)
    parent = Path.home() / ".local/state"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    success = True
    with tempfile.TemporaryDirectory(prefix="qwen-check-") as work, \
            tempfile.TemporaryDirectory(prefix="qwen-check-", dir=parent) as codex_state:
        tmp = Path(work)
        (tmp / "home").mkdir()
        for client in ("opencode", "codex", "claude"):
            state = Path(codex_state) if client == "codex" else tmp / "state"
            report = check(client, tmp, state)
            print(json.dumps(report), flush=True)
            success &= report["passed"]
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
