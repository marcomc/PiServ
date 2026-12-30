"""Regression tests for bounded Hermes writable-state reconciliation."""

import fcntl
import grp
import os
import pathlib
import pwd
import stat
import subprocess
import sys
import tempfile
import unittest

HELPER = pathlib.Path(__file__).resolve().parents[1] / "files/prepare-writable-state.py"


@unittest.skipUnless(
    sys.platform == "linux" and os.geteuid() == 0, "requires root on Linux"
)
class WritableStateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        os.chmod(self.temp.name, 0o755)
        self.home = pathlib.Path(self.temp.name) / "home"
        self.home.mkdir(mode=0o700)
        self.user = pwd.getpwnam("nobody")
        self.group = grp.getgrgid(self.user.pw_gid)
        self.uid = self.user.pw_uid
        self.gid = self.group.gr_gid
        os.chown(self.home, self.uid, self.gid)
        self.dirs = [
            self.home / name
            for name in (
                "runtime",
                "runtime/provider-plugins",
                "backups",
                "backups/config",
            )
        ]
        self.locks = [
            self.home / name
            for name in (
                "runtime/provider-plugins/.setup.lock",
                "config.yaml.lock",
                ".env.lock",
                "spawn-ledger.json.lock",
            )
        ]

    def fixture(self):
        for directory in self.dirs:
            directory.mkdir(mode=0o755)
            directory.chmod(0o755)
        for index, lock in enumerate(self.locks):
            lock.touch()
            lock.chmod(0o600 if index == 0 else 0o644)

    def run_helper(self, check=False):
        args = [
            sys.executable,
            str(HELPER),
            str(self.home),
            self.user.pw_name,
            self.group.gr_name,
        ]
        if check:
            args.append("--check")
        return subprocess.run(args, capture_output=True, text=True, check=False)

    def expect(self, output, check=False):
        result = self.run_helper(check)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), output)

    def test_fresh_missing_state_is_not_created(self):
        self.expect("unchanged", check=True)
        self.expect("unchanged")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_installer_state_preview_apply_and_convergence(self):
        self.fixture()
        self.expect("changed", check=True)
        self.assertTrue(all(path.stat().st_uid == 0 for path in self.dirs + self.locks))
        self.expect("changed")
        for path in self.dirs:
            self.assertEqual(
                (
                    path.stat().st_uid,
                    path.stat().st_gid,
                    stat.S_IMODE(path.stat().st_mode),
                ),
                (self.uid, self.gid, 0o700),
            )
        for index, path in enumerate(self.locks):
            self.assertEqual(
                (
                    path.stat().st_uid,
                    path.stat().st_gid,
                    stat.S_IMODE(path.stat().st_mode),
                ),
                (self.uid, self.gid, 0o600 if index == 0 else 0o644),
            )
        self.expect("unchanged")
        self.expect("unchanged", check=True)

    def test_runtime_identity_can_write_required_state(self):
        self.fixture()
        self.expect("changed")

        def drop_privileges():
            os.setgroups([])
            os.setgid(self.gid)
            os.setuid(self.uid)

        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "from pathlib import Path; import sys; h = Path(sys.argv[1]); "
                    "(h / 'runtime/active_sessions.lock').touch(); "
                    "(h / 'runtime/bot_live_delivery').write_text('delivery'); "
                    "(h / 'runtime/provider-plugins/staged').write_text('plugin'); "
                    "(h / 'backups/config/new.yaml').write_text('backup'); "
                    "[(h / name).open('a').close() for name in "
                    "['runtime/provider-plugins/.setup.lock', 'config.yaml.lock', "
                    "'.env.lock', 'spawn-ledger.json.lock']]"
                ),
                str(self.home),
            ],
            preexec_fn=drop_privileges,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.expect("unchanged")

    def test_recover_last_good_as_runtime_without_reading_or_changing_old_copy(self):
        self.fixture()
        self.expect("changed")
        config = self.home / "config.yaml"
        source = self.home / "managed"
        for path in [config, source]:
            path.write_text("model: {}\n")
            path.chmod(0o640)
            os.chown(path, 0, self.gid)
        root = self.home / "backups/config"
        previous = root / "config.yaml.good.20250101-010203"
        previous.write_text("private installer state")
        previous.chmod(0o600)
        previous_info = previous.stat()
        script = HELPER.with_name("seed-runtime-backup.py").read_text()

        def run(*flags):
            return subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    script,
                    str(source),
                    str(self.home),
                    *flags,
                ],
                user=self.uid,
                group=self.gid,
                extra_groups=[],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        self.assertEqual(run("--check"), "changed")
        self.assertEqual(list(root.iterdir()), [previous])
        self.assertEqual(run(), "changed")
        current = max(root.iterdir())
        self.assertEqual(current.read_bytes(), config.read_bytes())
        self.assertEqual(current.stat().st_uid, self.uid)
        self.assertEqual(stat.S_IMODE(current.stat().st_mode), 0o600)
        self.assertEqual(run(), "current")
        self.assertEqual(previous.stat().st_ino, previous_info.st_ino)
        self.assertEqual(previous.stat().st_uid, 0)
        self.assertEqual(previous.read_text(), "private installer state")

    def test_existing_data_and_nonempty_locks_are_untouched(self):
        self.fixture()
        data = [
            self.home / "runtime/active_sessions.lock",
            self.home / "runtime/bot_live_delivery",
            self.home / "backups/config/existing.yaml",
            self.home / "runtime/provider-plugins/plugin.py",
        ]
        for path in data:
            path.write_text("preserve")
        self.locks[1].write_text("active")
        paths = data + [self.locks[1]]
        before = [
            (p.stat().st_uid, p.stat().st_gid, p.stat().st_mode, p.read_bytes())
            for p in paths
        ]
        self.expect("changed")
        self.assertEqual(
            before,
            [
                (p.stat().st_uid, p.stat().st_gid, p.stat().st_mode, p.read_bytes())
                for p in paths
            ],
        )
        self.expect("unchanged")

    def test_service_owned_directory_mode_drift(self):
        self.fixture()
        for path in self.dirs:
            os.chown(path, self.uid, self.gid)
            path.chmod(0o750)
        self.expect("changed")
        self.expect("unchanged")

    def test_plugin_metadata_and_large_tree_are_writable_by_runtime(self):
        plugins = self.home / "plugins"
        plugins.mkdir(mode=0o700)
        metadata = plugins / ".install-metadata.json"
        metadata.write_text('{"example": {"revision": "original"}}')
        metadata.chmod(0o600)
        plugin = plugins / "example"
        plugin.mkdir()
        executable = plugin / "run"
        executable.write_text("fixture")
        executable.chmod(0o755)
        for index in range(1100):
            (plugin / f"file-{index}").touch()
        self.expect("changed", check=True)
        self.assertEqual(metadata.stat().st_uid, 0)
        self.expect("changed")
        self.assertEqual(metadata.stat().st_uid, self.uid)
        self.assertEqual(stat.S_IMODE(executable.stat().st_mode), 0o755)
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "from pathlib import Path; import sys; p=Path(sys.argv[1]); "
             "assert 'original' in p.read_text(); p.write_text('{\"updated\": true}')",
             str(metadata)],
            user=self.uid, group=self.gid, extra_groups=[], capture_output=True,
            text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.expect("unchanged")

    def test_linked_plugin_metadata_rejected_before_ownership_changes(self):
        plugins = self.home / "plugins"
        plugins.mkdir()
        target = self.home / "private"
        target.write_text("private")
        os.link(target, plugins / ".install-metadata.json")
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Linked plugin file", result.stderr)
        self.assertEqual(plugins.stat().st_uid, 0)
        self.assertEqual(target.stat().st_uid, 0)

    def test_partial_cache_locks_are_repaired_without_touching_payloads(self):
        partials = self.home / "cache/partials"
        locks = partials / ".locks"
        locks.mkdir(parents=True)
        lock = locks / ("a" * 64)
        lock.touch(mode=0o600)
        payload = partials / "download.part"
        payload.write_text("partial data")
        payload.chmod(0o600)
        self.expect("changed", check=True)
        self.assertEqual(lock.stat().st_uid, 0)
        with lock.open("rb") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertNotEqual(self.run_helper().returncode, 0)
        self.assertEqual(partials.stat().st_uid, 0)
        self.expect("changed")
        for path in (self.home / "cache", partials, locks, lock):
            self.assertEqual(path.stat().st_uid, self.uid)
        self.assertEqual(payload.stat().st_uid, 0)
        self.assertEqual(payload.read_text(), "partial data")
        self.expect("unchanged")

    def test_nonempty_partial_lock_rejected_before_changes(self):
        locks = self.home / "cache/partials/.locks"
        locks.mkdir(parents=True)
        (locks / ("b" * 64)).write_text("unexpected")
        self.assertNotEqual(self.run_helper().returncode, 0)
        self.assertEqual(locks.stat().st_uid, 0)

    def test_uv_cache_is_untouched_including_hardlinked_payload(self):
        uv = self.home / "cache/uv"
        (uv / "archive-v0").mkdir(parents=True)
        marker = uv / ".seeded"
        marker.write_text("a" * 64)
        marker.chmod(0o600)
        (uv / ".lock").touch()
        payload = uv / "archive-v0/package"
        payload.write_text("package")
        os.link(payload, self.home / "linked-package")
        before = payload.stat()
        self.expect("changed")
        self.assertEqual(marker.stat().st_uid, 0)
        self.assertEqual(uv.stat().st_uid, 0)
        self.assertEqual(payload.stat().st_uid, before.st_uid)
        self.assertEqual(payload.stat().st_nlink, 2)
        self.assertEqual(payload.read_text(), "package")
        self.expect("unchanged")

    def test_scratch_user_output_and_plugin_selection_are_writable(self):
        scratch = self.home / "cache/scratch"
        scratch.mkdir(parents=True, mode=0o700)
        output = scratch / "output"
        output.write_text("user output")
        output.chmod(0o600)
        selection = scratch.parent / "plugin-selection.json"
        selection.write_text("{}")
        selection.chmod(0o600)
        self.expect("changed")
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "from pathlib import Path; import sys; "
             "a,b=map(Path,sys.argv[1:]); assert a.read_text()=='user output'; "
             "a.write_text('updated'); b.write_text('{\\\"enabled\\\":true}')",
             str(output), str(selection)],
            user=self.uid, group=self.gid, extra_groups=[], capture_output=True,
            text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.expect("unchanged")

    def test_selected_cache_paths_reject_symlinks_before_repair(self):
        cache = self.home / "cache"
        cache.mkdir()
        target = self.home / "private"
        target.write_text("private")
        (cache / "plugin-selection.json").symlink_to(target)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(cache.stat().st_uid, 0)
        self.assertEqual(target.stat().st_uid, 0)

    def test_symlink_rejected_before_any_mutation(self):
        self.fixture()
        self.locks[-1].unlink()
        sentinel = self.home / "sentinel"
        sentinel.write_text("private")
        self.locks[-1].symlink_to(sentinel)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe entry type", result.stderr)
        self.assertTrue(all(path.stat().st_uid == 0 for path in self.dirs))
        self.assertEqual(sentinel.read_text(), "private")

    def test_hardlink_rejected_before_any_mutation(self):
        self.fixture()
        self.locks[-1].unlink()
        sentinel = self.home / "sentinel"
        sentinel.touch()
        os.link(sentinel, self.locks[-1])
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Linked lock", result.stderr)
        self.assertTrue(all(path.stat().st_uid == 0 for path in self.dirs))
        self.assertEqual(sentinel.stat().st_uid, 0)

    def test_directory_link_and_foreign_owner_rejected(self):
        self.fixture()
        os.chown(self.dirs[-1], 1, 1)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Foreign owner", result.stderr)
        self.assertEqual(self.dirs[0].stat().st_uid, 0)
        os.chown(self.dirs[-1], 0, 0)
        self.dirs[-1].rmdir()
        self.dirs[-1].symlink_to(self.dirs[0], target_is_directory=True)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe entry type", result.stderr)
        self.assertEqual(self.dirs[0].stat().st_uid, 0)

    def test_writable_root_lock_rejected_before_mutation(self):
        self.fixture()
        self.locks[-1].chmod(0o666)
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsafe root lock permissions", result.stderr)
        self.assertTrue(all(path.stat().st_uid == 0 for path in self.dirs))

    def test_home_symlink_ancestor_rejected(self):
        self.fixture()
        alias = pathlib.Path(self.temp.name) / "alias"
        alias.symlink_to(self.home, target_is_directory=True)
        result = subprocess.run(
            [
                sys.executable,
                str(HELPER),
                str(alias),
                self.user.pw_name,
                self.group.gr_name,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(all(path.stat().st_uid == 0 for path in self.dirs))

    def test_held_root_lock_rejected_before_mutation(self):
        self.fixture()
        with self.locks[-1].open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(all(path.stat().st_uid == 0 for path in self.dirs))


if __name__ == "__main__":
    unittest.main()
