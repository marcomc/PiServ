"""Regression tests for isolated Hermes PM ownership reconciliation."""

import fcntl
import grp
import hashlib
import os
import pathlib
import pwd
import stat
import subprocess
import sys
import tempfile
import unittest

HELPER = pathlib.Path(__file__).resolve().parents[1] / "files/configure-pm-ownership.py"


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0, "requires root on Linux")
class PMOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/root")
        self.addCleanup(self.temp.cleanup)
        self.home = pathlib.Path(self.temp.name)
        self.checkout = pathlib.Path("/opt/hermes-agent")
        key = hashlib.sha256(str(self.checkout).encode()).hexdigest()[:16]
        self.state = self.home / "installs" / key
        self.venv = self.state / "environments" / ("a" * 32) / "venv"
        self.venv.mkdir(parents=True)
        self.cache = self.home / "cache/uv/archive-v0/package"
        self.cache.mkdir(parents=True)
        self.source = self.cache / "module.py"
        self.source.write_text("fixture content\n")
        self.source.chmod(0o644)
        self.selected = self.venv / "module.py"
        os.link(self.source, self.selected)
        self.user = pwd.getpwnam("nobody")
        self.group = grp.getgrgid(65534)

    def run_helper(self):
        return subprocess.run(
            [sys.executable, str(HELPER), str(self.home), str(self.checkout),
             str(self.venv), self.user.pw_name, self.group.gr_name],
            capture_output=True, text=True, check=False,
        )

    def test_service_built_generation_requires_explicit_handoff(self):
        generation = self.venv.parent
        for path in (generation, self.venv):
            os.chown(path, self.user.pw_uid, self.group.gr_gid)
            path.chmod(0o750)
        self.selected.unlink()
        self.selected.write_text("service build\n")
        os.chown(self.selected, self.user.pw_uid, self.group.gr_gid)
        self.selected.chmod(0o640)
        rejected = self.run_helper()
        self.assertNotEqual(rejected.returncode, 0)
        with self.selected.open("r+") as old:
            original = os.fstat(old.fileno())
            result = subprocess.run(
                [sys.executable, str(HELPER), str(self.home), str(self.checkout),
                 str(self.venv), self.user.pw_name, self.group.gr_name,
                 "--allow-service-generation"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotEqual(self.selected.stat().st_ino, original.st_ino)
            old.write("old descriptor")
            old.flush()
            self.assertEqual(self.selected.read_text(), "service build\n")
        self.assertEqual(self.selected.stat().st_uid, 0)
        self.assertEqual(generation.stat().st_uid, 0)
        self.assertEqual(self.run_helper().stdout.strip(), "unchanged")

    def test_service_built_held_lock_is_not_replaced(self):
        lock = self.venv / ".lock"
        lock.touch()
        os.chown(lock, self.user.pw_uid, self.group.gr_gid)
        lock.chmod(0o600)
        with lock.open("r+") as held:
            original = os.fstat(held.fileno())
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            command = [
                sys.executable, str(HELPER), str(self.home), str(self.checkout),
                str(self.venv), self.user.pw_name, self.group.gr_name,
                "--allow-service-generation",
            ]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(lock.stat().st_ino, original.st_ino)
            self.assertEqual(lock.stat().st_uid, self.user.pw_uid)
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(lock.stat().st_ino, original.st_ino)
        self.assertEqual(lock.stat().st_uid, 0)

    def test_nonstandard_service_lock_is_rejected(self):
        lock = self.venv / ".lock"
        lock.write_text("unexpected lock content")
        os.chown(lock, self.user.pw_uid, self.group.gr_gid)
        lock.chmod(0o600)
        with lock.open("r+") as held:
            original = os.fstat(held.fileno())
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run(
                [sys.executable, str(HELPER), str(self.home), str(self.checkout),
                 str(self.venv), self.user.pw_name, self.group.gr_name,
                 "--allow-service-generation"],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Unsafe service-built PM lock", result.stderr)
            self.assertEqual(lock.stat().st_ino, original.st_ino)

    def test_service_built_hardlink_is_rejected(self):
        unsafe = self.venv / "unsafe"
        unsafe.write_text("private")
        os.chown(unsafe, self.user.pw_uid, self.group.gr_gid)
        os.link(unsafe, self.venv / "alias")
        result = subprocess.run(
            [sys.executable, str(HELPER), str(self.home), str(self.checkout),
             str(self.venv), self.user.pw_name, self.group.gr_name,
             "--allow-service-generation"],
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe service-built PM file", result.stderr)
        self.assertEqual(unsafe.stat().st_uid, self.user.pw_uid)

    def test_selected_cache_link_is_detached_and_converges(self):
        original = self.source.stat()
        other = self.state / "environments" / ("b" * 32) / "venv/module.py"
        other.parent.mkdir(parents=True)
        os.link(self.source, other)
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "changed")
        self.assertEqual(self.source.stat().st_ino, original.st_ino)
        self.assertEqual(self.source.stat().st_gid, original.st_gid)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o644)
        self.assertEqual(other.stat().st_ino, original.st_ino)
        self.assertEqual(stat.S_IMODE(other.stat().st_mode), 0o644)
        self.assertNotEqual(self.selected.stat().st_ino, original.st_ino)
        self.assertEqual(self.selected.stat().st_uid, 0)
        self.assertEqual(self.selected.stat().st_gid, self.group.gr_gid)
        self.assertEqual(stat.S_IMODE(self.selected.stat().st_mode), 0o640)
        self.assertEqual(self.selected.read_bytes(), self.source.read_bytes())
        again = self.run_helper()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(again.stdout.strip(), "unchanged")

    def test_unrecognized_link_is_rejected_before_mutation(self):
        sentinel = self.home / "sentinel"
        sentinel.write_text("private")
        sentinel.chmod(0o600)
        os.link(sentinel, self.venv / "unsafe")
        original = self.selected.stat()
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to change a hard-linked PM file", result.stderr)
        self.assertEqual(self.selected.stat().st_ino, original.st_ino)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(sentinel.stat().st_mode), 0o600)

    def test_writable_cache_file_is_not_trusted(self):
        self.source.chmod(0o666)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe PM file", result.stderr)
        self.assertEqual(self.selected.stat().st_ino, self.source.stat().st_ino)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o666)

    def test_writable_selected_directory_is_rejected(self):
        self.venv.chmod(0o777)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe PM directory", result.stderr)
        self.assertEqual(self.selected.stat().st_ino, self.source.stat().st_ino)

    def test_cache_link_in_tools_is_still_rejected(self):
        tools = self.home / "tools"
        tools.mkdir()
        os.link(self.source, tools / "module.py")
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to change a hard-linked PM file", result.stderr)
        self.assertEqual(self.selected.stat().st_ino, self.source.stat().st_ino)

    def test_writable_runtime_file_is_rejected(self):
        unsafe = self.venv / "unsafe.py"
        unsafe.write_text("untrusted")
        os.chown(unsafe, self.user.pw_uid, self.group.gr_gid)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe PM file", result.stderr)
        self.assertEqual(unsafe.stat().st_uid, self.user.pw_uid)
        self.assertEqual(self.selected.stat().st_ino, self.source.stat().st_ino)

    def test_empty_uv_lock_is_replaced_without_copying(self):
        lock = self.venv / ".lock"
        lock.touch()
        lock.chmod(0o666)
        with lock.open("r+") as old:
            original = os.fstat(old.fileno())
            result = self.run_helper()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotEqual(lock.stat().st_ino, original.st_ino)
            old.write("old descriptor")
            old.flush()
            self.assertEqual(lock.read_bytes(), b"")
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o640)
        self.assertEqual(self.run_helper().stdout.strip(), "unchanged")

    def test_held_uv_lock_stops_reconciliation(self):
        lock = self.venv / ".lock"
        lock.touch()
        lock.chmod(0o666)
        with lock.open("r+") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_helper()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.selected.stat().st_ino, self.source.stat().st_ino)

    def test_nested_writable_lock_is_rejected(self):
        lock = self.venv / "nested/.lock"
        lock.parent.mkdir()
        lock.touch()
        lock.chmod(0o666)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe PM file", result.stderr)
        self.assertEqual(self.selected.stat().st_ino, self.source.stat().st_ino)


if __name__ == "__main__":
    unittest.main()
