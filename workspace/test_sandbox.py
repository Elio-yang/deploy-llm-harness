"""Offline tests with disposable files and commands. Use python3 -IBS test_sandbox.py."""
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sandbox


class Isolation(unittest.TestCase):
    def checked(self, command, files=None):
        result = sandbox.run(files or {}, command)
        self.assertEqual(result['exit_code'], 0, result['output'][:180])
        return result

    def rejected(self, reason, *args, **kwargs):
        with self.assertRaises(sandbox.SandboxError) as ctx:
            sandbox.run(*args, **kwargs)
        self.assertEqual(ctx.exception.code, reason)

    def test_python_round_trip(self):
        initial = {'input/test.txt': b'hello\n', 'small.bin': bytes(range(256))}
        data = self.checked("""python3 - <<'PY'
import os, pathlib, threading, subprocess
assert os.getcwd() == "/workspace"
assert os.getuid() == os.getgid() == 65534
assert len(os.sched_getaffinity(0)) <= 2
assert pathlib.Path("small.bin").read_bytes() == bytes(range(256))
t = threading.Thread(target=lambda: print("thread"))
t.start()
t.join()
subprocess.run(["mkdir","outputs"], check=True)
pathlib.Path("outputs/test.txt").write_text(pathlib.Path("input/test.txt").read_text().upper())
pathlib.Path("/tmp/scratch").write_text("transient")
PY""", initial)
        self.assertIn("thread", data['output'])
        self.assertEqual(data['files'], {**initial, 'outputs/test.txt': b'HELLO\n'})
        self.assertNotIn('outputs/test.txt', initial)
        other = self.checked('test ! -e /tmp/scratch; test ! -e outputs/test.txt')
        self.assertFalse(other['files'])
        self.assertEqual(self.checked('cat outputs/test.txt', data['files'])['output'], 'HELLO\n')

    def test_compilers_build_and_execute(self):
        files = {
            'a.c': b'#include <stdio.h>\nint main(void){puts("C_OK");}\n',
            'b.cpp': b'#include <iostream>\nint main(){std::cout << "CPP_OK\\n";}\n',
            'Makefile': b'all:\n\tgcc a.c -o cprog\n\tg++ b.cpp -o cpprog\n',
        }
        run = self.checked('set -e; make all; ./cprog; ./cpprog', files)
        self.assertIn("C_OK", run['output'])
        self.assertIn("CPP_OK", run['output'])
        self.assertIn("C_OK", self.checked('./cprog', run['files'])['output'])

    def test_offline_git(self):
        result = self.checked('git init -q && git add file && git status --porcelain',
                              {'file': b'disposable'})
        self.assertIn("A  file", result['output'])
        self.assertIn('.git/index', result['files'])

    def test_no_host_mounts_or_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            sentinel = Path(tmp) / "local-test-only"
            sentinel.write_text(secrets.token_hex(32))
            marker = secrets.token_hex(16)
            cmd = """python3 - <<'PY'
import os, pathlib, socket
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert os.statvfs('/usr/bin').f_flag & os.ST_RDONLY
assert os.statvfs('/usr/lib').f_flag & os.ST_RDONLY
assert 'TEMP_TEST_MARKER' not in os.environ
assert 'SSH_AUTH_SOCK' not in os.environ
for outside in ['/_dummy', '/usr/bin/_dummy', '/etc/_dummy', '../_dummy']:
    try:
        pathlib.Path(outside).write_text('not allowed')
    except OSError:
        pass
    else:
        raise AssertionError('unexpected write')
for private in ('/home','/root','/u','/p','/tmp/someone_else','/sys','/run','/proc/self',
                '/var/run/docker.sock','/dev/nvidia0','/usr/local',""" + repr(str(sentinel)) + """):
    assert not pathlib.Path(private).exists()
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    try:
        socket.socket(family).close()
    except PermissionError:
        pass
    else:
        raise AssertionError('unexpected network')
print('isolated')
PY"""
            baseline = sentinel.read_text()
            with patch.dict(os.environ, {'TEMP_TEST_MARKER':marker}):
                result = self.checked(cmd)
            self.assertEqual(result['output'].strip(), 'isolated')
            self.assertEqual(sentinel.read_text(), baseline)
            self.assertNotIn(marker, str(result))

    def test_symbols_and_special_files_never_exported(self):
        for cmd in ('ln -s base link', 'ln base other', 'mkfifo pipe'):
            with self.subTest(cmd=cmd):
                # The policy can deny the syscall before a special file even exists.
                command = 'if ' + cmd + '; then exit 0; else exit 22; fi'
                try:
                    response = sandbox.run({'base':b'fixture'},command)
                    self.assertEqual(response['exit_code'],22)
                    self.assertEqual(response['files'], {'base':b'fixture'})
                except sandbox.SandboxError as exc:
                    self.assertEqual(exc.code, 'invalid_snapshot')

    def test_names_and_quotas(self):
        for path in ('../file','/file','dir/./file','dir//file','bad\\name','z/'*16+'x',
                     'n\nx','\u202e','f'*241,'name/'):
            self.rejected('invalid_snapshot',{path:b'x'},'true')
        self.rejected('invalid_snapshot',{'f':b'', 'f/g':b''},'true')
        self.rejected('quota',{'large':b'A'*(sandbox.MAX_FILE+1)},'true')
        self.rejected('quota',{str(i):b'a' for i in range(257)},'true')
        self.rejected('quota',{},'for i in {0..256}; do : > "data$i"; done')
        self.rejected('invalid_command',{},'echo invalid\0cmd')
        self.rejected('invalid_command',{},' ')

    def test_stderr_and_nonzero_exit(self):
        r = sandbox.run({}, 'echo stdout; echo stderr >&2; exit 47')
        self.assertEqual(r['output'], 'stdout\nstderr\n')
        self.assertEqual(r['exit_code'],47)
        self.assertFalse(r['truncated'])

    def test_snapshot_larger_than_a_pipe(self):
        files = {'one': b'X' * (8 << 20), 'two': b'Y' * (8 << 20)}
        result = sandbox.run(files, 'wc -c one two', timeout=12)
        self.assertEqual(result['exit_code'], 0)
        self.assertIn('16777216 total', result['output'])
        self.assertEqual(result['files'], files)

    def test_output_limit(self):
        r = self.checked('seq 17000')
        self.assertTrue(r['truncated'])
        self.assertEqual(len(r['output']),sandbox.MAX_OUTPUT)

    def test_timeout_and_cancel(self):
        before = time.monotonic()
        self.rejected('timeout',{},'sleep 6', timeout=0.35)
        self.assertLess(time.monotonic()-before,4)
        self.rejected('cancelled',{},'echo never',cancelled=lambda: True)
        before = time.monotonic()
        self.rejected('cancelled',{},'sleep 6',cancelled=lambda: time.monotonic()-before>0.35)
        self.assertLess(time.monotonic()-before,4)

    def test_no_orphan_writers(self):
        r = self.checked('(sleep 10; echo late > late) & echo done')
        self.assertEqual(r['files'],{})
        self.assertEqual(r['output'],'done\n')

    def test_no_unsandboxed_fallback(self):
        with patch.object(sandbox.subprocess,'Popen',side_effect=FileNotFoundError()):
            self.rejected('sandbox_unavailable',{},'echo never')


if __name__ == '__main__':
    unittest.main()
