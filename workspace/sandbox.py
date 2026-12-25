"""Isolated execution for the Qwen workspace. Linux amd64/arm64, Python 3.10+.

Every invocation runs under a fresh systemd user scope. Only the trusted
launcher sees the host. No project path is ever mounted in the sandbox.
"""
import base64
import ctypes as C
import errno
import json
import math
import os
from pathlib import Path
import platform
import resource
import secrets
import selectors
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
MEMORY = 512 << 20
TASKS = 40
MAX_FILE = 8 << 20
MAX_BYTES = 16 << 20
MAX_COMMAND = 32 << 10
MAX_OUTPUT = 24 << 10
ERRORS = ("cancelled", "timeout", "invalid_command", "invalid_snapshot",
          "quota", "sandbox_failed", "sandbox_unavailable")


class SandboxError(Exception):
    def __init__(self, code):
        self.code = code if code in ERRORS else "sandbox_failed"
        super().__init__(self.code)


def _validate(files):
    if not isinstance(files, dict):
        raise SandboxError("invalid_snapshot")
    total = 0
    dirs = set()
    if len(files) > 256:
        raise SandboxError("quota")
    for name, data in files.items():
        if (not isinstance(name, str) or not isinstance(data, bytes)
                or not name.isprintable() or "\\" in name or len(name.encode()) > 240):
            raise SandboxError("invalid_snapshot")
        parts = name.split("/")
        if len(parts) > 16 or any(p in ("", ".", "..") for p in parts):
            raise SandboxError("invalid_snapshot")
        dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))
        total += len(data)
        if len(dirs) > 512 or total > MAX_BYTES or len(data) > MAX_FILE:
            raise SandboxError("quota")
    if dirs.intersection(files):
        raise SandboxError("invalid_snapshot")


def _fd(label, data):
    fd = os.memfd_create(label)
    if data and os.write(fd, data) != len(data):
        raise RuntimeError()
    os.lseek(fd, 0, 0)
    os.set_inheritable(fd, True)
    return fd


class _Arg(C.Structure):
    _fields_ = [("arg", C.c_uint), ("op", C.c_uint), ("a", C.c_uint64), ("b", C.c_uint64)]


def _filter():
    """Default EPERM. Native ABI only; no socket, unshare, setns, ptrace or mount."""
    lib = C.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [C.c_uint32]
    lib.seccomp_init.restype = C.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [C.c_void_p, C.c_uint32, C.c_int,
                                           C.c_uint, C.POINTER(_Arg)]
    lib.seccomp_export_bpf.argtypes = [C.c_void_p, C.c_int]
    lib.seccomp_release.argtypes = [C.c_void_p]
    allow = 0x7fff0000
    ctx = lib.seccomp_init(0x50000 | errno.EPERM)
    if not ctx:
        raise RuntimeError()

    def rule(name, arg=None, action=allow):
        nr = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
        if nr < 0:
            # An ABI may have no legacy syscall, e.g. open on arm64.
            if name in ("clone", "clone3", "execve", "ioctl", "openat"):
                raise RuntimeError()
            return
        if lib.seccomp_rule_add_array(ctx, action, nr, int(arg is not None),
                                      C.byref(arg) if arg is not None else None):
            raise RuntimeError()

    try:
        for name in """
            read write readv writev pread64 pwrite64 preadv pwritev preadv2 pwritev2
            close close_range open openat openat2 creat stat stat64 fstat fstat64
            statx lstat newfstatat fstatat64 statfs fstatfs access faccessat faccessat2
            getcwd chdir fchdir getdents getdents64 readlink readlinkat rename renameat
            renameat2 mkdir mkdirat rmdir unlink unlinkat link linkat symlink symlinkat
            truncate ftruncate fchmod chmod fchmodat fchmodat2 fchown chown lchown fchownat
            lseek flock fcntl dup dup2 dup3 fsync fdatasync fallocate fadvise64
            umask utimes utimensat utime futimesat getxattr lgetxattr fgetxattr
            listxattr llistxattr flistxattr sendfile copy_file_range splice tee
            mmap munmap mprotect mremap madvise msync brk arch_prctl
            gettid getpid getppid getuid geteuid getgid getegid getgroups
            getresuid getresgid getpgrp getpgid getsid set_tid_address
            set_robust_list get_robust_list rseq membarrier futex futex_waitv
            sigaltstack rt_sigaction rt_sigprocmask rt_sigreturn rt_sigsuspend
            rt_sigtimedwait rt_sigpending rt_sigqueueinfo rt_tgsigqueueinfo
            kill tkill tgkill sched_yield sched_getaffinity sched_getparam
            sched_getscheduler sched_rr_get_interval getpriority getcpu
            execve fork vfork wait4 waitid exit exit_group restart_syscall
            uname getrandom getrusage times sysinfo getrlimit setrlimit prlimit64
            clock_gettime clock_nanosleep clock_getres nanosleep gettimeofday
            time alarm getitimer setitimer timer_create timer_settime timer_delete
            timer_gettime timer_getoverrun poll ppoll select pselect6
            epoll_create epoll_create1 epoll_ctl epoll_wait epoll_pwait epoll_pwait2
            eventfd eventfd2 pipe pipe2 timerfd_create timerfd_settime timerfd_gettime
            signalfd signalfd4 inotify_init inotify_init1 inotify_add_watch
            inotify_rm_watch socketpair sendmsg recvmsg recvfrom sendto shutdown
            getsockopt setsockopt getsockname getpeername
        """.split():
            rule(name)
        # seccomp SCMP_CMP_MASKED_EQ: legacy clone flags must not request
        # namespaces. clone3 has a pointer argument, so request libc fallback.
        namespace_mask = 0x7e020080
        rule("clone", _Arg(0, 7, namespace_mask, 0))
        rule("clone3", action=0x50000 | errno.ENOSYS)
        # make asks libc to reset its effective identity before spawning;
        # only the unprivileged sandbox UID/GID exists in this user namespace.
        for name in ("setresuid", "setresgid"):
            rule(name, _Arg(1, 4, 65534, 0))
        # Pure pipe/terminal introspection and nonblocking mode.
        for op in (0x5401, 0x5413, 0x541b, 0x5421, 0x5450, 0x5451):
            rule("ioctl", _Arg(1, 4, op, 0))
        for op in (1, 2, 3, 4, 15, 16, 21, 38, 39):
            rule("prctl", _Arg(0, 4, op, 0))
        fd = _fd("syscall-profile", b"")
        if lib.seccomp_export_bpf(ctx, fd) != 0 or os.lseek(fd, 0, 0) != 0:
            raise RuntimeError()
        return fd
    finally:
        lib.seccomp_release(ctx)


def _limits(unit):
    path = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().split("::", 1)[1].lstrip("/")
    if path.name != unit:
        raise RuntimeError()
    for name, limit in (("memory.max", MEMORY), ("pids.max", TASKS), ("memory.swap.max", 0)):
        if int((path / name).read_text().strip()) > limit:
            raise RuntimeError()
    # User managers on these hosts do not delegate a CPU controller.
    # Affinity plus the seccomp ban on changing it limits the whole tree.
    cpus = sorted(os.sched_getaffinity(0))[:2]
    os.sched_setaffinity(0, cpus)
    for key, value in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, 30),
                       (resource.RLIMIT_FSIZE, MAX_FILE), (resource.RLIMIT_NOFILE, 128),
                       (resource.RLIMIT_AS, 2 << 30), (resource.RLIMIT_MEMLOCK, 0)):
        resource.setrlimit(key, (value, value))


def _launch(unit):
    _limits(unit)
    if platform.machine() not in ("x86_64", "aarch64"):
        raise RuntimeError()
    profile = _filter()
    name = ".scratch-" + secrets.token_hex(16)
    args = ["/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--as-pid-1",
            "--uid", "65534", "--gid", "65534", "--hostname", "workspace",
            "--cap-drop", "ALL", "--new-session", "--die-with-parent", "--clearenv"]
    # Explicit system runtimes only. No /etc bind, project bind, /proc,
    # /sys, real home, /run, /opt, /usr/local or host device tree.
    for path in ("/usr/bin", "/usr/lib", "/usr/lib64", "/usr/libexec", "/usr/include",
                 "/usr/share/git-core", "/usr/share/gcc", "/usr/share/perl",
                 "/usr/share/perl5", "/usr/share/zoneinfo", "/usr/share/fonts",
                 "/usr/share/poppler", "/usr/share/vim", "/usr/share/terminfo",
                 "/usr/share/pkgconfig", "/usr/share/nodejs", "/usr/share/cmake",
                 *map(str, Path("/usr/share").glob("cmake-[0-9]*"))):
        if Path(path).is_dir():
            if os.stat(path).st_uid != 0 or os.stat(path).st_mode & 0o022:
                raise RuntimeError()
            args += ["--ro-bind", path, path]
    for src, dst in (("usr/bin", "/bin"), ("usr/lib", "/lib"), ("usr/lib64", "/lib64"),
                     ("/workspace/" + name, "/tmp"), ("/tmp", "/var/tmp"),
                     ("/tmp", "/dev/shm")):
        args += ["--symlink", src, dst]
    # Resolve trusted distro symlinks without mounting the host's /etc.
    for name in ("gcc", "g++", "cpp", "cc", "c++", "gcc-ar", "gcc-nm", "gcc-ranlib",
                 "which", "awk", "nawk", "f77", "f95", "gfortran", "yacc", "lua", "vim"):
        alias = Path("/etc/alternatives") / name
        if alias.is_symlink():
            target = alias.resolve()
            if target.parent == Path("/usr/bin") and target.is_file():
                args += ["--symlink", str(target), str(alias)]
    for path in ("/dev/null", "/dev/zero", "/dev/urandom", "/dev/random"):
        args += ["--dev-bind", path, path]
    for dst, content in (
        ("/etc/passwd", b"builder:x:65534:65534:Builder:/workspace:/bin/bash\n"),
        ("/etc/group", b"builder:x:65534:\n"),
        ("/etc/nsswitch.conf", b"passwd: files\ngroup: files\nhosts: files\n"),
        ("/guest.py", (HERE / "guest.py").read_bytes()),
    ):
        args += ["--ro-bind-data", str(_fd("guest", content)), dst]
    for k, v in dict(PATH="/usr/bin:/bin", HOME="/workspace", LANG="C.UTF-8",
                     USER="builder", LOGNAME="builder", TMPDIR="/tmp", TERM="dumb",
                     XDG_CACHE_HOME="/tmp/cache", PYTHONDONTWRITEBYTECODE="1",
                     OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2",
                     GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0").items():
        args += ["--setenv", k, v]
    args += ["--tmpfs", "/workspace", "--chdir", "/workspace", "--remount-ro", "/",
             "--seccomp", str(profile), "--", "/usr/bin/python3", "-IBS", "/guest.py"]
    os.execve(args[0], args, {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})


def _clean_env():
    return {"PATH": "/usr/bin:/bin", "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
            "LANG": "C.UTF-8"}


def _stop(proc, unit):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        subprocess.run(["/usr/bin/systemctl", "--user", "kill", "--signal=KILL", unit],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=2, env=_clean_env())
    except (OSError, subprocess.TimeoutExpired):
        pass
    proc.wait(timeout=3)


def _exchange(process, packet, cancelled, deadline):
    # communicate(input, timeout=...) may leave a partial stdin write which
    # cannot be resumed by passing None on Python 3.10. Pump both explicitly.
    position = 0
    response = bytearray()
    with selectors.DefaultSelector() as sel:
        for stream, interest in ((process.stdin, selectors.EVENT_WRITE),
                                 (process.stdout, selectors.EVENT_READ)):
            os.set_blocking(stream.fileno(), False)
            sel.register(stream, interest)
        while sel.get_map() or process.poll() is None:
            if cancelled():
                raise SandboxError("cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SandboxError("timeout")
            if not sel.get_map():
                try:
                    process.wait(timeout=min(0.1, remaining))
                except subprocess.TimeoutExpired:
                    pass
                continue
            for key, mask in sel.select(min(0.1, remaining)):
                try:
                    if mask == selectors.EVENT_WRITE:
                        position += os.write(key.fd, packet[position:position+65536])
                        if position == len(packet):
                            sel.unregister(process.stdin)
                            process.stdin.close()
                    else:
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            sel.unregister(process.stdout)
                        response.extend(chunk)
                        if len(response) > (25 << 20):
                            raise SandboxError("quota")
                except BlockingIOError:
                    continue
    return response


def run(files, command, cancelled=lambda: False, timeout=45):
    """Execute one command in a new scope. Return the new snapshot, never apply it here."""
    _validate(files)
    if not isinstance(command, str) or not command.strip() or "\0" in command:
        raise SandboxError("invalid_command")
    try:
        if len(command.encode("utf-8")) > MAX_COMMAND:
            raise SandboxError("invalid_command")
    except UnicodeError:
        raise SandboxError("invalid_command") from None
    timeout = min(float(timeout), 60.0)
    if not 0 < timeout <= 60.0:
        raise SandboxError("timeout")
    if cancelled():
        raise SandboxError("cancelled")
    if os.getuid() == 0:
        raise SandboxError("sandbox_unavailable")
    unit = "qwen-job-" + secrets.token_hex(12) + ".scope"
    args = ["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect",
            "--unit=" + unit, "-p", f"MemoryMax={MEMORY}", "-p", "MemorySwapMax=0",
            "-p", f"TasksMax={TASKS}", "-p", f"RuntimeMaxSec={math.ceil(timeout) + 4}",
            "/usr/bin/setpriv", "--no-new-privs", "--inh-caps=-all", "--ambient-caps=-all",
            "/usr/bin/python3", "-IBS", str(Path(__file__).resolve()), "--scope", unit]
    packet = json.dumps({"command": command, "files": {
        key: base64.b64encode(data).decode("ascii") for key, data in files.items()
    }}, separators=(",", ":")).encode()
    deadline = time.monotonic() + timeout
    try:
        with subprocess.Popen(args, cwd="/", env=_clean_env(), start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, close_fds=True) as process:
            try:
                data = _exchange(process, packet, cancelled, deadline)
            finally:
                if process.poll() is None:
                    _stop(process, unit)
            if process.returncode or not data:
                raise SandboxError("sandbox_unavailable")
        if cancelled():
            raise SandboxError("cancelled")
        answer = json.loads(data)
        if "error" in answer:
            raise SandboxError(answer["error"])
        result = {k: base64.b64decode(v, validate=True) for k, v in answer["files"].items()}
        _validate(result)
        output, exit_code, truncated = answer["output"], answer["exit_code"], answer["truncated"]
        if type(exit_code) is not int or type(truncated) is not bool or not isinstance(output, str):
            raise SandboxError("sandbox_failed")
        if len(output) > MAX_OUTPUT:
            raise SandboxError("quota")
        return dict(files=result, output=output, exit_code=exit_code, truncated=truncated)
    except (OSError, TypeError, ValueError, AttributeError, KeyError,
            RecursionError, subprocess.SubprocessError):
        raise SandboxError("sandbox_unavailable") from None


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--scope":
        sys.exit(2)
    _launch(sys.argv[2])
