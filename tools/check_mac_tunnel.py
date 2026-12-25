"""Exercise the Mac launcher locally with simulated SSH and no network connections."""
import os
from pathlib import Path
import subprocess
import tempfile

SOURCE = Path(__file__).with_name("qwen-mac.command").read_text()
SSH = r"""#!/bin/sh
set -eu
printf '%s\n' "$@" >> "$HOME/args"
printf 'Private mock credential on PTY\n'
if [ -e "$HOME/retry" ] && [ "$CASE" != repeat ]; then exit 0; fi
if [ -n "${QWEN_DIAG:-}" ]; then
    echo 'debug2: channel 7: read failed rfd 15 maxlen 32768: Broken pipe' > "$QWEN_DIAG/gh200.log"
fi
case "$CASE" in
    ok) exit 0 ;;
    channel) ;;
    portal) echo 'Read from remote host jump.example.invalid: Connection reset by peer' >&2 ;;
    log) echo 'client_loop: send disconnect: Broken pipe' > "$QWEN_DIAG/portal.log" ;;
    denied) echo 'Permission denied (publickey).' >&2; echo 'Broken pipe' >&2 ;;
    direct|repeat) echo 'Read from remote host gpu.example.invalid: Connection reset by peer' >&2 ;;
esac
exit 255
"""


def check(shell, case, options, expected, retries, reason=''):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        fake = folder / 'fake-ssh'
        fake.write_text(SSH)
        fake.chmod(0o700)
        script = folder / 'test'
        call = '/usr/bin/ssh "$@"'
        assert SOURCE.count(call) == 1
        script.write_text(SOURCE.replace(call, '"$HOME/fake-ssh" "$@"')
                          .replace('sleep "$delay"', 'echo "$delay" >> "$HOME/retry"'))
        result = subprocess.run([shell, str(script), *options.split()], timeout=10, capture_output=True,
                                text=True, env={'HOME':tmp, 'PATH':'/usr/bin:/bin', 'CASE':case,
                                  'QWEN_REMOTE':'user@gpu.example.invalid', 'QWEN_JUMP':'user@jump.example.invalid',
                                  'QWEN_UID':'1000', 'QWEN_ROOT':'/srv/harness'})
        assert result.returncode == expected, (case, result.stderr)
        assert result.stdout.count('Private mock credential on PTY') == len(retries)+1
        assert 'Private mock' not in result.stderr and 'channel 7:' not in result.stderr
        attempts = folder / 'retry'
        assert (attempts.read_text().splitlines() if attempts.exists() else []) == retries
        args = (folder / 'args').read_text().splitlines()
        first = args[:args.index('/srv/harness/tools/qwen-all')+1]
        assert first.count('-L') == 4
        assert all(any(a.startswith(f'127.0.0.1:{p}:') for a in first) for p in (18080,18081,18083,18084))
        assert 'BatchMode=yes' in first and 'ExitOnForwardFailure=yes' in first
        direct = '--direct' in options
        assert ('ProxyCommand=none' in first) == direct
        assert ('@jump.example.invalid' in ' '.join(first)) != direct
        logs = folder / 'Library/Logs/Qwen'
        assert logs.exists() == ('--diagnose' in options)
        if logs.exists():
            times = sorted(logs.rglob('times.txt'))
            assert len(times) == len(retries)+1
            details = times[0].read_text()
            assert ('Route direct' if direct else 'Route portal') in details and 'elapsed' in details
            if reason:
                assert 'Observed '+reason in details
            for file in logs.rglob('*'):
                assert file.stat().st_mode & 0o077 == 0
                if file.is_file():
                    assert 'Private mock' not in file.read_text()


if __name__ == '__main__':
    opts = '--diagnose --reconnect'
    for shell in ('/bin/sh','/bin/bash'):
        check(shell, 'ok', '', 0, [])
        check(shell, 'channel', opts, 255, [], 'unclassified')
        check(shell, 'portal', opts, 0, ['5'], 'portal-connection-reset')
        check(shell, 'direct', '--direct '+opts, 0, ['5'], 'direct-connection-reset')
        check(shell, 'log', opts, 0, ['5'], 'transport-error')
        check(shell, 'denied', opts, 255, [], 'setup-error')
        check(shell, 'repeat', '--direct '+opts, 255, ['5','10','20'], 'direct-connection-reset')
        check(shell, 'portal', '--reconnect', 0, ['5'])
        check(shell, 'portal', '--diagnose', 255, [], 'portal-connection-reset')
        print('PASS', shell, '9 offline launcher scenarios')
