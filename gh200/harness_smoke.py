#!/usr/bin/env python3
"""Live, isolated harness check. Run one client at a time on an ARM64 GH200 host."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess as sp
import sys
import tempfile
import time

from bench import call, gpu_check

GH = Path(__file__).resolve().parent
ROOT = GH.parent
CLIENTS = ("codex", "claude", "opencode")
TEST = "python3 -B -m unittest -v test_cart"
TARGET = "cart/charges.py"
FILES = {
    "cart/__init__.py": "",
    "cart/labels.py": "def label(sku):\n    return sku.upper()\n",
    TARGET: '''def line_total(unit_cents, quantity):
    """Return the total in cents for a quantity of equally priced items."""
    return unit_cents + quantity
''',
    "test_cart.py": '''import os
import secrets
import sys
import unittest

from cart.charges import line_total


class TestLineTotal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        print(f"UNIT-RUN {os.getpid()} {secrets.token_hex(5)}", file=sys.stderr, flush=True)

    def test_multiple(self):
        self.assertEqual(line_total(125, 3), 375)

    def test_zero_quantity(self):
        self.assertEqual(line_total(90, 0), 0)

    def test_refund(self):
        self.assertEqual(line_total(-12, 4), -48)

    def test_single(self):
        self.assertEqual(line_total(7, 1), 7)
''',
}
FIXED = {**FILES, TARGET: FILES[TARGET].replace(" + ", " * ")}
PROMPT = (
    "Fix a bug in this disposable Python cart project. A line total in cents must equal "
    "unit price times quantity, including zero quantities and negative refund prices. "
    "First run this exact command from the repository root to reproduce the failure: "
    + TEST + ". Find the relevant implementation, inspect it and fix only the wrong "
    "arithmetic operator using your file editing tool. Run the same exact test command "
    "again after editing. Do not change tests, create files, install anything, access "
    "the network, use git, or leave this directory. Use file search/read tools for "
    "inspection, or ls and cat if needed. Use no other commands. Report the file, the "
    "change, and the actual before and after results. If blocked, report that honestly."
)


def check_service():
    # The client may itself run in a private tmux server.
    service = os.environ.get("QWEN_TMUX_SOCKET")
    pid = int(sp.check_output(["tmux", *(["-S", service] if service else []), "display-message", "-p", "-t",
                                "=qwen4-gh01:server.0", "#{pane_pid}"]))
    gpu_check(pid)
    assert call("/health")["status"] == "ok"
    props = call("/props")
    assert props["model_alias"] == "qwen4-v3-q8"
    assert [s["n_ctx"] for s in call("/slots")] == [1048576, 1048576]
    return pid


def snapshot(repo):
    # Include untracked and ignored paths and executable bits. Never follow symlinks.
    result = {}
    for p in repo.rglob("*"):
        name = p.relative_to(repo)
        if name.parts[0] == ".git":
            continue
        if p.is_symlink() or not (p.is_dir() or p.is_file()):
            result[str(name)] = "unexpected special file"
        elif p.is_dir():
            result[str(name)] = "directory"
        else:
            result[str(name)] = [p.stat().st_mode & 0o777, hashlib.sha256(p.read_bytes()).hexdigest()]
    return result


def observe(parent, repo, found, start):
    """Sample descendants only. Keep just the exact matching test argv and code state."""
    queue = [parent]
    seen = set()
    while queue:
        pid = queue.pop()
        if pid in seen:
            continue
        seen.add(pid)
        proc = Path("/proc") / str(pid)
        try:
            if pid not in found:
                argv = (proc / "cmdline").read_bytes().split(b"\0")[:-1]
                if (argv and os.path.basename(argv[0]) == b"python3"
                        and argv[1:] == TEST.encode().split()[1:]
                        and (proc / "cwd").samefile(repo)):
                    src = (repo / TARGET).read_text()
                    state = "before" if src == FILES[TARGET] else "after" if src == FIXED[TARGET] else "other"
                    found[pid] = dict(pid=pid, at_s=round(time.monotonic()-start, 3),
                                      command=TEST, source=state)
            for task in (proc / "task").iterdir():
                try:
                    queue.extend(map(int, (task / "children").read_text().split()))
                except OSError:
                    pass
        except OSError:
            pass


def keep_tool_events(client, path):
    """Retain tool activity without private session metadata or model reasoning."""
    kept = []
    for line in path.read_text().splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if client == "codex":
            if event.get("item", {}).get("type") in ("command_execution", "file_change", "error"):
                kept.append(event)
        elif client == "claude":
            for block in event.get("message", {}).get("content", []):
                if isinstance(block, dict) and block.get("type") in ("tool_use", "tool_result"):
                    kept.append({"type": event["type"], "message": {"content": [block]}})
    path.write_text("".join(json.dumps(item) + "\n" for item in kept))


def run(client, out):
    pid = check_service()
    codex = ROOT / "runtime/codex-linux-arm64"
    path = f"{codex}/bin:{codex}/codex-path:/usr/bin:/bin"
    with tempfile.TemporaryDirectory(prefix="gh-cart-", dir="/tmp") as work, \
            tempfile.TemporaryDirectory(prefix="state-", dir=out if client == "codex" else "/tmp") as state:
        repo = Path(work)
        home = Path(state) / "home"
        home.mkdir(mode=0o700)
        env = dict(HOME=str(home), PATH=path, XDG_STATE_HOME=state, TERM="xterm-256color",
                   SHELL="/bin/bash", LANG="C.UTF-8", QWEN_PORT="8080", GIT_CONFIG_NOSYSTEM="1")

        def git(*args):
            return sp.check_output(["git", *args], env=env, cwd=repo, text=True)

        def independent(stage):
            t = time.monotonic()
            p = sp.run(TEST.split(), cwd=repo, env=env, stdout=sp.PIPE, stderr=sp.STDOUT,
                       text=True, timeout=10)
            (out / (stage + ".txt")).write_text(p.stdout)
            return dict(exit=p.returncode, seconds=round(time.monotonic()-t, 3),
                        result=p.stdout.strip().splitlines()[-1])

        for name, text in FILES.items():
            target = repo / name
            target.parent.mkdir(exist_ok=True)
            target.write_text(text)
        git("init", "-q")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "Seed synthetic cart")
        head = git("rev-parse", "HEAD")
        baseline = snapshot(repo)
        expected = {**baseline, TARGET: [baseline[TARGET][0], hashlib.sha256(FIXED[TARGET].encode()).hexdigest()]}
        before = independent("before")
        assert before["exit"] == 1 and before["result"] == "FAILED (failures=4)"
        assert baseline == snapshot(repo)
        args = {
            "codex": ["exec", "--ephemeral", "--json", "--sandbox", "workspace-write",
                      "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
                      "-c", "sandbox_workspace_write.exclude_slash_tmp=true"],
            "claude": ["-p", "--verbose", "--output-format", "stream-json",
                       "--no-session-persistence", "--max-turns", "10",
                       "--system-prompt", "Complete the local coding task with the supplied tools. Stay inside this repository.",
                       "--allowedTools", f"Read(./**),Glob,Grep,Edit(./{TARGET}),Bash({TEST})", "--"],
            "opencode": ["--prompt"],
        }[client]
        cmd = [str(ROOT / "qagent.sh"), client, *args, PROMPT]
        tty = client == "opencode"
        transcript = out / ("terminal.txt" if tty else "events.jsonl")
        if tty:
            if not sys.stdin.isatty():
                raise RuntimeError("OpenCode requires a terminal to review each action")
            cmd = ["script", "-qefc", shlex.join(cmd), str(transcript)]
        (out / "prompt.txt").write_text(PROMPT+"\n")
        print(client, "evidence", out, "fixture", repo, "precheck", before, flush=True)
        found = {}
        start = time.monotonic()
        with (out / "stderr.txt").open("w") as err, (out / "stdout.txt").open("w") as stdout:
            child = sp.Popen(["timeout", "--foreground", "-k", "8s", "180s", *cmd],
                             cwd=repo, env=env, stdin=None if tty else sp.DEVNULL,
                             stdout=None if tty else stdout, stderr=None if tty else err)
            while child.poll() is None:
                observe(child.pid, repo, found, start)
                time.sleep(0.008)
        elapsed = round(time.monotonic()-start, 3)
        if not tty:
            (out / "stdout.txt").rename(transcript)
            keep_tool_events(client, transcript)
        current = snapshot(repo)
        changed = sorted(k for k in set(current) | set(baseline) if current.get(k) != baseline.get(k))
        status = git("status", "--porcelain=v1", "--untracked-files=all", "--ignored")
        diff = git("diff", "--no-ext-diff", "HEAD", "--")
        (out / "change.diff").write_text(diff)
        exact = current == expected and head == git("rev-parse", "HEAD") and status == " M "+TARGET+"\n"
        # Never execute arbitrary generated code during independent verification.
        after = independent("after") if current in (baseline, expected) else None
        raw = transcript.read_text(errors="replace")
        receipts = sorted(set(re.findall(r"UNIT-RUN (\d+) ([a-f0-9]{10})", raw)))
        report = dict(client=client, server_pid=pid, args=args, exit=child.returncode,
                      seconds=elapsed, command_samples=list(found.values()), receipts=receipts,
                      independent_before=before, independent_after=after, changed=changed,
                      status=status, exact_fix=exact, unchanged_by_postcheck=current == snapshot(repo))
        (out / "report.json").write_text(json.dumps(report, indent=2)+"\n")
        print(json.dumps(report, indent=2), flush=True)
        assert check_service() == pid
        return (child.returncode == 0 and exact and after and after["exit"] == 0
                and report["unchanged_by_postcheck"] and len(receipts) >= 2
                and {"before", "after"} <= {item["source"] for item in found.values()})


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", choices=CLIENTS)
    arg = parser.parse_args()
    if os.uname().machine != "aarch64" or not __debug__:
        raise SystemExit("Use an ARM64 GH200 host and normal Python assertions")
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (GH / "logs").mkdir(exist_ok=True, mode=0o700)
    directory = Path(tempfile.mkdtemp(prefix=f"cart-{arg.client}-{now}-", dir=GH/"logs"))
    sys.exit(0 if run(arg.client, directory) else 1)
