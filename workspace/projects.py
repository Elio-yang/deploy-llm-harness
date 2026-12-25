"""Private, per-chat file snapshots. The broker serializes project operations.

Only this process accesses the host store. A sandbox receives a value copy of
the files. No user/model path is passed directly to a host path lookup.
"""
import errno
import os
from contextlib import contextmanager
from functools import wraps
from itertools import islice
from pathlib import Path
import re
import stat
import weakref

MAX_FILES = 256
MAX_DIRS = 512
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_PROJECTS = 32

_ID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_ROOT_ENTRY = re.compile(r"\.(" + _ID + r")\.(stage|backup|removed)")
_DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_RDONLY
_READ = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_RDONLY
_WRITE = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_CREAT | os.O_EXCL | os.O_WRONLY


class ProjectError(Exception):
    """Fixed codes can be sent to a client without disclosing host paths."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def validate_path(path):
    if (type(path) is not str or not path or len(path) > 240 or
            not path.isprintable() or "\\" in path or len(path.encode("utf-8")) > 240):
        raise ProjectError("invalid_path")
    parts = path.split("/")
    if len(parts) > 16 or any(part in ("", ".", "..") for part in parts):
        raise ProjectError("invalid_path")
    return path


def validate_files(files):
    if type(files) is not dict:
        raise ProjectError("invalid_files")
    if len(files) > MAX_FILES:
        raise ProjectError("quota")
    directories = set()
    size = 0
    for path, content in files.items():
        validate_path(path)
        if type(content) is not bytes:
            raise ProjectError("invalid_files")
        size += len(content)
        if size > MAX_TOTAL_BYTES or len(content) > MAX_FILE_BYTES:
            raise ProjectError("quota")
        parent = path.rpartition("/")[0]
        while parent and parent not in directories:
            if parent in files:
                raise ProjectError("invalid_files")
            directories.add(parent)
            if len(directories) > MAX_DIRS:
                raise ProjectError("quota")
            parent = parent.rpartition("/")[0]


def _check_id(chat_id):
    if type(chat_id) is not str or not re.fullmatch(_ID, chat_id):
        raise ProjectError("invalid_project")


def _errors(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EPERM, errno.EACCES):
                raise ProjectError("unsafe") from None
            if exc.errno in (errno.EDQUOT, errno.ENOSPC):
                raise ProjectError("quota") from None
            raise ProjectError("storage") from None
    return wrapped


def _private(st):
    if st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ProjectError("unsafe")


def _open_root(root):
    # Walk from /, rejecting any symlink before the root as well. Never
    # chmod an existing directory that might belong to a different service.
    parts = Path(root).absolute().parts[1:]
    if not parts or ".." in parts:
        raise ProjectError("unsafe")
    parent = os.open("/", _DIR)
    try:
        for name in parts:
            created = False
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
                created = True
            except FileExistsError:
                pass
            child = os.open(name, _DIR, dir_fd=parent)
            os.close(parent)
            parent = child
            if created:
                _private(os.fstat(parent))
                os.fchmod(parent, 0o700)
        _private(os.fstat(parent))
        return parent
    except BaseException:
        os.close(parent)
        raise


def _info(parent, name):
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def _verify(st, directory, dev):
    _private(st)
    if st.st_dev != dev:
        raise ProjectError("unsafe")
    if directory:
        if not stat.S_ISDIR(st.st_mode):
            raise ProjectError("unsafe")
    elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ProjectError("unsafe")


@contextmanager
def _entry(parent, name, directory):
    # Validate both the directory entry and the opened object. A raced
    # symlink fails at open, a replaced inode or new hard link fails below.
    dev = os.fstat(parent).st_dev
    before = _info(parent, name)
    _verify(before, directory, dev)
    fd = os.open(name, _DIR if directory else _READ, dir_fd=parent)
    try:
        opened = os.fstat(fd)
        _verify(opened, directory, dev)
        if not os.path.samestat(before, opened):
            raise ProjectError("unsafe")
        yield fd
        after = _info(parent, name)
        _verify(after, directory, dev)
        if not os.path.samestat(opened, after):
            raise ProjectError("unsafe")
    finally:
        os.close(fd)


def _mkdir(parent, name):
    os.mkdir(name, 0o700, dir_fd=parent)
    with _entry(parent, name, True) as fd:
        os.fchmod(fd, 0o700)


def _exists(parent, name):
    try:
        st = _info(parent, name)
    except FileNotFoundError:
        return False
    _verify(st, True, os.fstat(parent).st_dev)
    return True


def _walk(root, *, remove=False, collect=True):
    # Bound memory and open descriptors even for an invalid on-disk tree.
    files = {}
    directories = total = count = 0

    def visit(parent, prefix):
        nonlocal directories, total, count
        # Snapshot a bounded list before removal since mutating a directory
        # during enumeration is not portable across local filesystems and NFS.
        with os.scandir(parent) as entries:
            names = [e.name for e in islice(entries, MAX_DIRS + MAX_FILES + 1)]
        if len(names) > MAX_DIRS + MAX_FILES:
            raise ProjectError("quota")
        for name in names:
            path = validate_path(prefix + name)
            st = _info(parent, name)
            if stat.S_ISDIR(st.st_mode):
                directories += 1
                if directories > MAX_DIRS:
                    raise ProjectError("quota")
                with _entry(parent, name, True) as child:
                    visit(child, path + "/")
                if remove:
                    os.rmdir(name, dir_fd=parent)
                continue
            count += 1
            if count > MAX_FILES:
                raise ProjectError("quota")
            with _entry(parent, name, False) as fd:
                if collect and not remove:
                    size = os.fstat(fd).st_size
                    total += size
                    if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                        raise ProjectError("quota")
                    with os.fdopen(fd, "rb", closefd=False) as f:
                        contents = f.read(size + 1)
                    if len(contents) != size:
                        raise ProjectError("storage")
                    files[path] = contents
            if remove:
                os.unlink(name, dir_fd=parent)
    visit(root, "")
    return files


def _populate(parent, files):
    # Only create new directories and files in a fresh private tree.
    tree = {}
    for path, contents in files.items():
        parts = path.split("/")
        leaf = tree
        for directory in parts[:-1]:
            leaf = leaf.setdefault(directory, {})
        leaf[parts[-1]] = contents

    def put(fd, node):
        for name, value in node.items():
            if isinstance(value, dict):
                _mkdir(fd, name)
                with _entry(fd, name, True) as child:
                    put(child, value)
            else:
                out = os.open(name, _WRITE, 0o600, dir_fd=fd)
                with os.fdopen(out, "wb") as target:
                    _verify(os.fstat(out), False, os.fstat(fd).st_dev)
                    target.write(value)
                    target.flush()
                    os.fsync(out)
        os.fsync(fd)
    put(parent, tree)


class Projects:
    """One owner-only root for a serialized broker, keyed by chat UUID."""

    @_errors
    def __init__(self, root):
        self._fd = _open_root(root)
        self._close = weakref.finalize(self, os.close, self._fd)
        # Recover transactions interrupted by a process exit. A missing live
        # tree means the replacement never reached its commit point.
        for name in os.listdir(self._fd):
            match = _ROOT_ENTRY.fullmatch(name)
            if match:
                self._recover(match[1])

    def close(self):
        if self._close.alive:
            self._close()
            self._fd = -1

    def _rename(self, old, new):
        os.rename(old, new, src_dir_fd=self._fd, dst_dir_fd=self._fd)
        os.fsync(self._fd)

    def _discard(self, name):
        if _exists(self._fd, name):
            with _entry(self._fd, name, True) as fd:
                _walk(fd, remove=True)
            os.rmdir(name, dir_fd=self._fd)
            os.fsync(self._fd)

    def _recover(self, chat_id):
        _check_id(chat_id)
        _private(os.fstat(self._fd))
        backup = "." + chat_id + ".backup"
        if _exists(self._fd, backup):
            if _exists(self._fd, chat_id):
                self._discard(backup)
            else:
                self._rename(backup, chat_id)
        self._discard("." + chat_id + ".stage")
        self._discard("." + chat_id + ".removed")

    @_errors
    def list_projects(self):
        _private(os.fstat(self._fd))
        projects = []
        with os.scandir(self._fd) as entries:
            for entry in entries:
                if re.fullmatch(_ID, entry.name) and _exists(self._fd, entry.name):
                    projects.append(entry.name)
                    if len(projects) > MAX_PROJECTS:
                        raise ProjectError("quota")
        return sorted(projects)

    @_errors
    def create(self, chat_id):
        self._recover(chat_id)
        if _exists(self._fd, chat_id):
            return
        if len(self.list_projects()) >= MAX_PROJECTS:
            raise ProjectError("quota")
        _mkdir(self._fd, chat_id)
        os.fsync(self._fd)

    @_errors
    def load(self, chat_id):
        self._recover(chat_id)
        if not _exists(self._fd, chat_id):
            raise ProjectError("not_found")
        with _entry(self._fd, chat_id, True) as root:
            return _walk(root)

    def _preflight(self, chat_id):
        # Fail before replacing/removing a tree modified externally to include
        # links, special files, unsuitable ownership or enlarged permissions.
        with _entry(self._fd, chat_id, True) as current:
            _walk(current, collect=False)

    @_errors
    def commit(self, chat_id, files):
        self._recover(chat_id)
        if not _exists(self._fd, chat_id):
            raise ProjectError("not_found")
        if type(files) is not dict:
            raise ProjectError("invalid_files")
        if len(files) > MAX_FILES:
            raise ProjectError("quota")
        snapshot = files.copy()
        validate_files(snapshot)
        self._preflight(chat_id)
        stage = "." + chat_id + ".stage"
        backup = "." + chat_id + ".backup"
        _mkdir(self._fd, stage)
        try:
            with _entry(self._fd, stage, True) as fd:
                _populate(fd, snapshot)
            self._rename(chat_id, backup)
            self._rename(stage, chat_id)
        except BaseException:
            self._recover(chat_id)
            raise
        self._discard(backup)

    @_errors
    def delete(self, chat_id):
        self._recover(chat_id)
        if not _exists(self._fd, chat_id):
            raise ProjectError("not_found")
        self._preflight(chat_id)
        removed = "." + chat_id + ".removed"
        self._rename(chat_id, removed)
        self._discard(removed)
