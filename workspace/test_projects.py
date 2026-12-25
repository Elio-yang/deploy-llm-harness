"""Offline tests for the private file store. Use /usr/bin/python3 -IBS test_projects.py."""
import errno
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import projects


class Storage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="qwen-storage-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.path = self.base / "private" / "projects"
        self.chat, self.other = str(uuid4()), str(uuid4())
        self.outside = self.base / "outside"
        self.outside.write_bytes(b"untouched")
        self.outside.chmod(0o600)
        self.store = projects.Projects(self.path)
        self.addCleanup(self.store.close)
        self.store.create(self.chat)

    def rejects(self, expected, fn, *args):
        with self.assertRaises(projects.ProjectError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, expected)
        self.assertEqual(str(caught.exception), expected)

    def test_resumption_and_isolation(self):
        sample = {"src/main.py": b"print(42)", ".gitignore": b"*.pyc", "plots/λ.bin": b"\x00\xff"}
        self.store.commit(self.chat, sample)
        self.store.create(self.chat)
        self.store.create(self.other)
        self.store.commit(self.other, {"src/main.py": b"2"})
        self.assertEqual(self.store.list_projects(), sorted([self.chat, self.other]))
        self.assertEqual(self.store.load(self.chat), sample)
        self.assertEqual((self.path / self.chat / "plots/λ.bin").read_bytes(), b"\x00\xff")
        for entry in [self.path, *self.path.rglob("*")]:
            self.assertEqual(stat.S_IMODE(entry.stat().st_mode), 0o700 if entry.is_dir() else 0o600)
        other = projects.Projects(self.path)
        self.addCleanup(other.close)
        self.assertEqual(other.load(self.chat), sample)
        self.store.commit(self.chat, {"src": b"now a file"})
        self.assertEqual(other.load(self.chat), {"src": b"now a file"})
        self.store.delete(self.chat)
        self.assertEqual(list(self.path.iterdir()), [self.path / self.other])
        self.assertEqual(other.load(self.other), {"src/main.py": b"2"})
        self.rejects("not_found", self.store.load, self.chat)
        self.rejects("not_found", self.store.commit, self.chat, {})

    def test_explicit_allocation_and_ids(self):
        self.rejects("not_found", self.store.load, self.other)
        self.rejects("not_found", self.store.commit, self.other, {})
        self.rejects("not_found", self.store.delete, self.other)
        for value in ["", None, 0, "plain", self.chat + "/..", "../" + self.other,
                      self.chat.upper(), self.chat + "\n", self.chat.replace("-", "")]:
            for fn in [self.store.create, self.store.load, self.store.delete]:
                self.rejects("invalid_project", fn, value)
        self.assertEqual(self.store.list_projects(), [self.chat])

    def test_path_validation(self):
        for bad in ["", 123, None, "/tmp/x", "../outside", "a/./b", "a//b", "x/", ".",
                    "a/../outside", ".git/../../x", "a\\b", "\x00f", "a\nf", "a\tb",
                    "a\x7ff", "a\u202eabc", "x\udc9c", "é"*121, "x"*241, "d/"*16 + "e"]:
            self.rejects("invalid_path", projects.validate_path, bad)
            self.rejects("invalid_path", self.store.commit, self.chat, {bad:b"bad"})
        for good in ["a b", "a/b/c", "é"*120, ".env", "d/"*15+"f"]:
            self.assertEqual(projects.validate_path(good), good)
        self.assertEqual(self.store.load(self.chat), {})

    def test_snapshot_conflicts_and_limits(self):
        for bad in [[], None, {"a": 0}, {"a": "text"}, {"a": b"", "a/b/c":b""},
                    {"a/b/c": b"", "a": b""}]:
            self.rejects("invalid_files", projects.validate_files, bad)
        big = b"x" * projects.MAX_FILE_BYTES
        projects.validate_files({"a":big, "b":big})
        projects.validate_files({str(i):b"" for i in range(projects.MAX_FILES)})
        self.store.commit(self.chat, {"a":b"keep"})
        for bad in [{"a":big+b"x"}, {"a":big, "b":big, "c":b"x"},
                    {str(i):b"" for i in range(projects.MAX_FILES+1)},
                    {str(i)+"/a/b/c/d":b"" for i in range(150)}]:
            self.rejects("quota", self.store.commit, self.chat, bad)
        self.assertEqual(self.store.load(self.chat), {"a":b"keep"})

    def test_project_quota(self):
        with mock.patch.object(projects, "MAX_PROJECTS", 2):
            self.store.create(self.other)
            self.store.create(self.chat)
            self.rejects("quota", self.store.create, str(uuid4()))
            self.store.delete(self.other)
            self.store.create(str(uuid4()))

    def test_root_symlinks_and_permissions(self):
        root = self.base / "alias"
        root.symlink_to(self.path, target_is_directory=True)
        self.rejects("unsafe", projects.Projects, root)
        self.rejects("unsafe", projects.Projects, root / "sub")
        self.assertFalse((self.path / "sub").exists())
        self.path.chmod(0o750)
        self.rejects("unsafe", projects.Projects, self.path)
        self.rejects("unsafe", self.store.load, self.chat)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o750)

    def test_roots_stay_pinned(self):
        pinned = self.path.with_name("pinned")
        self.path.rename(pinned)
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        self.path.symlink_to(elsewhere, target_is_directory=True)
        self.store.commit(self.chat, {"file":b"here"})
        self.assertEqual((pinned / self.chat / "file").read_bytes(), b"here")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_project_dir_symlink(self):
        alias = self.path / self.other
        alias.symlink_to(self.path / self.chat, target_is_directory=True)
        self.rejects("unsafe", self.store.create, self.other)
        self.rejects("unsafe", self.store.load, self.other)
        self.rejects("unsafe", self.store.commit, self.other, {})
        self.rejects("unsafe", self.store.delete, self.other)
        self.assertTrue(alias.is_symlink())

    def test_unsafe_links_and_special_files(self):
        path = self.path / self.chat / "link"
        self.store.create(self.other)
        self.store.commit(self.other, {"item":b"private"})
        other = self.path / self.other / "item"
        for create in [lambda:path.symlink_to(self.outside),
                       lambda:os.link(self.outside, path),
                       lambda:path.symlink_to(other.parent, target_is_directory=True),
                       lambda:os.link(other, path), lambda:os.mkfifo(path, mode=0o600)]:
            create()
            self.rejects("unsafe", self.store.load, self.chat)
            self.rejects("unsafe", self.store.commit, self.chat, {"new":b"new"})
            self.rejects("unsafe", self.store.delete, self.chat)
            path.unlink()
            self.assertEqual(self.outside.read_bytes(), b"untouched")
            self.assertEqual(self.store.load(self.other), {"item":b"private"})

    def test_raced_replacement(self):
        self.store.commit(self.chat, {"file": b"original"})
        file = self.path / self.chat / "file"
        real_open = os.open

        def swap(name, flags, *args, **kwargs):
            if name == "file":
                file.rename(file.with_name("old"))
                file.write_bytes(b"replacement")
                file.chmod(0o600)
            return real_open(name, flags, *args, **kwargs)

        with mock.patch.object(os, "open", swap):
            self.rejects("unsafe", self.store.load, self.chat)

    def test_failed_commit_preserves_old_version(self):
        self.store.commit(self.chat, {"before":b"old"})
        real = self.store._rename

        def fault(source, dest):
            if dest == self.chat and source.endswith(".stage"):
                raise OSError(errno.EIO, "synthetic failure")
            real(source, dest)

        with mock.patch.object(self.store, "_rename", side_effect=fault):
            self.rejects("storage", self.store.commit, self.chat, {"after":b"new"})
        self.assertEqual(self.store.load(self.chat), {"before": b"old"})
        self.assertEqual(list(self.path.iterdir()), [self.path / self.chat])

    def test_recover_interrupted_save_and_delete(self):
        live = self.path / self.chat
        backup = self.path / ("." + self.chat + ".backup")
        stage = self.path / ("." + self.chat + ".stage")
        removed = self.path / ("." + self.chat + ".removed")
        sample = {"nested/document":b"old"}
        self.store.commit(self.chat, sample)
        live.rename(backup)
        stage.mkdir(mode=0o700)
        reopened = projects.Projects(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.load(self.chat), sample)
        self.assertFalse(stage.exists())
        live.rename(backup)
        live.mkdir(mode=0o700)
        self.assertEqual(reopened.load(self.chat), {})
        self.assertFalse(backup.exists())
        live.rename(removed)
        self.rejects("not_found",reopened.load,self.chat)
        self.assertFalse(removed.exists())


if __name__ == "__main__":
    unittest.main()
