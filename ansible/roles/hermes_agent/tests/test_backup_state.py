"""Exercise private backup publication, verification and isolated restoration."""

import importlib.util
import os
import sqlite3
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


SPEC = importlib.util.spec_from_file_location(
    "backup_state", Path(__file__).parents[1] / "files/backup-state.py"
)
BACKUP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BACKUP)


class BackupStateTests(unittest.TestCase):
    """Use only disposable fixtures, including a live SQLite WAL."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.output = self.root / "output"
        self.home.mkdir(mode=0o700)
        self.output.mkdir(mode=0o700)
        (self.home / "config.yaml").write_text("model: fixture\n")
        (self.home / ".ssh").mkdir(mode=0o700)
        (self.home / ".ssh/key").write_bytes(b"fixture private key")
        (self.home / ".ssh/key").chmod(0o600)
        (self.home / "key-link").symlink_to(".ssh/key")

    def test_round_trip_and_retention(self):
        """Restore contents, links and modes, and prune only managed archives."""
        old = self.output / "hermes-backup-20200101T010101000000Z.zip"
        legacy = self.output / "hermes-backup-2020-01-01-010101.zip"
        old.write_bytes(b"old")
        legacy.write_bytes(b"legacy")
        os.utime(old, (1, 1))
        name, count = BACKUP.backup(self.home, self.output, 30)
        self.assertGreater(count, 0)
        self.assertFalse(old.exists())
        self.assertTrue(legacy.exists())
        archive = self.output / name
        self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
        destination = self.root / "restore"
        destination.mkdir(mode=0o700)
        BACKUP.restore(archive, destination)
        key = destination / ".ssh/key"
        self.assertEqual(key.read_bytes(), b"fixture private key")
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual((key.stat().st_uid, key.stat().st_gid),
                         ((self.home / ".ssh/key").stat().st_uid,
                          (self.home / ".ssh/key").stat().st_gid))
        self.assertEqual(os.readlink(destination / "key-link"), ".ssh/key")
        with self.assertRaisesRegex(ValueError, "empty"):
            BACKUP.restore(archive, destination)

    def test_missing_and_unreadable_never_publish_or_prune(self):
        """A missing required file or an unreadable entry leaves prior backups."""
        previous = self.output / "hermes-backup-20200101T010101000000Z.zip"
        previous.write_bytes(b"previous")
        os.utime(previous, (1, 1))
        (self.home / "config.yaml").unlink()
        with self.assertRaisesRegex(ValueError, "config.yaml"):
            BACKUP.backup(self.home, self.output, 1)
        (self.home / "config.yaml").write_text("fixture")
        original_open = os.open

        def deny_key(path, *args, **kwargs):
            if path == "key":
                raise PermissionError("fixture denied")
            return original_open(path, *args, **kwargs)

        with mock.patch.object(BACKUP.os, "open", side_effect=deny_key):
            with self.assertRaises(PermissionError):
                BACKUP.backup(self.home, self.output, 1)
        self.assertEqual(list(self.output.iterdir()), [previous])
        self.assertEqual(previous.read_bytes(), b"previous")

    def test_corruption_and_unsafe_paths_are_rejected(self):
        """Reject payload changes and archive paths outside the restore root."""
        name, _ = BACKUP.backup(self.home, self.output, 30)
        with zipfile.ZipFile(self.output / name, "a") as archive:
            archive.writestr("../escape", b"bad")
        with zipfile.ZipFile(self.output / name) as archive:
            with self.assertRaisesRegex(ValueError, "inventory"):
                BACKUP.verify_archive(archive)
        self.assertFalse(BACKUP.valid_name("../escape"))
        self.assertFalse(BACKUP.valid_name("/escape"))

    def test_user_mcp_dependencies_are_not_treated_as_runtime_cache(self):
        """Retain manually managed MCP code and its nested dependencies."""
        for name in ("custom-mcp/.venv/bin/tool", "custom-mcp/node_modules/pkg/index.js",
                     "custom-mcp/.git/config", "tools/manual-mcp"):
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("user-managed")
        name, _ = BACKUP.backup(self.home, self.output, 30)
        with zipfile.ZipFile(self.output / name) as archive:
            for name in ("custom-mcp/.venv/bin/tool", "custom-mcp/node_modules/pkg/index.js",
                         "custom-mcp/.git/config", "tools/manual-mcp"):
                self.assertEqual(archive.read(name), b"user-managed")

    def test_user_state_and_profile_round_trip(self):
        """Preserve editable user state and secrets in both home and profile."""
        files = {
            "config.yaml": b"mcp_servers: {manual: {command: uvx}}\n",
            "auth.json": b'{"token": "fixture"}',
            ".env": b"TOKEN=fixture\n",
            "memories/MEMORY.md": b"remembered\n",
            "skills/custom/SKILL.md": b"custom skill\n",
            "plugins/custom/__init__.py": b"# user plugin\n",
            "cron/jobs.json": b'[{"enabled": false}]',
            "profiles/other/config.yaml": b"plugins: {disabled: [custom]}\n",
            "profiles/other/auth.json": b'{"token": "profile fixture"}',
            "profiles/other/memories/MEMORY.md": b"profile memory\n",
            "profiles/other/skills/custom/SKILL.md": b"profile skill\n",
            "profiles/other/cron/jobs.json": b"[]",
        }
        for name, content in files.items():
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            path.chmod(0o600)
        db = sqlite3.connect(self.home / "profiles/other/state.db")
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower(), "wal")
        db.execute("CREATE TABLE messages (text TEXT)")
        db.execute("INSERT INTO messages VALUES ('profile history')")
        db.commit()
        self.assertGreater((self.home / "profiles/other/state.db-wal").stat().st_size, 0)
        name, _ = BACKUP.backup(self.home, self.output, 30)
        destination = self.root / "restore"
        destination.mkdir(mode=0o700)
        BACKUP.restore(self.output / name, destination)
        for path, content in files.items():
            restored = destination / path
            self.assertEqual(restored.read_bytes(), content)
            self.assertEqual(stat.S_IMODE(restored.stat().st_mode), 0o600)
        self.assertFalse((destination / "profiles/other/state.db-wal").exists())
        restored_db = sqlite3.connect(
            (destination / "profiles/other/state.db").as_uri() + "?mode=ro&immutable=1", uri=True
        )
        self.addCleanup(restored_db.close)
        self.assertEqual(restored_db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.assertEqual(restored_db.execute("SELECT text FROM messages").fetchall(),
                         [("profile history",)])

    def test_only_standard_uv_cache_is_reconstructed(self):
        """Exclude only uv cache directories while restoring user data and secrets."""
        files = {
            ".cache/uv/archive-v0/package/module.py": b"disposable",
            "cache/uv/archive-v0/package/module.py": b"disposable",
            "cache/pnpm/store/package": b"disposable",
            "profiles/delegation/.cache/uv/archive-v0/package/module.py": b"disposable",
            "profiles/other/.cache/uv/package": b"disposable",
            "profiles/delegation/.cache/other/token": b"profile private",
            "profiles/delegation/config.yaml": b"profile config",
            "profiles/delegation/nested/.cache/uv/user": b"keep nested",
            "profiles/delegation/.cache/uv-other/secret": b"keep adjacent",
            "profiles/.hidden/.cache/uv/secret": b"keep non-profile",
            "profiles/Bad/.cache/uv/secret": b"keep non-profile",
            "cache/uvx/user": b"keep old path",
            "cache/other/credentials": b"private",
            ".cache/other/user-file": b"keep",
            "config.yaml": b"mcp_servers: {manual: {command: uvx}}\n",
            "credentials.env": b"private token",
        }
        for name, content in files.items():
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        linked = self.home / "profiles/linked/.cache/uv"
        linked.parent.mkdir(parents=True)
        linked.symlink_to("../../../cache/other", target_is_directory=True)
        name, _ = BACKUP.backup(self.home, self.output, 30)
        destination = self.root / "restore"
        destination.mkdir(mode=0o700)
        BACKUP.restore(self.output / name, destination)
        self.assertTrue((destination / "profiles/linked/.cache/uv").is_symlink())
        self.assertEqual(os.readlink(destination / "profiles/linked/.cache/uv"), "../../../cache/other")
        self.assertFalse((destination / ".cache/uv").exists())
        self.assertFalse((destination / "cache/uv").exists())
        self.assertFalse((destination / "cache/pnpm").exists())
        self.assertFalse((destination / "profiles/delegation/.cache/uv").exists())
        self.assertFalse((destination / "profiles/other/.cache/uv").exists())
        for path, content in files.items():
            if content != b"disposable":
                self.assertEqual((destination / path).read_bytes(), content)

    def test_pm_download_locks_are_excluded_but_other_cache_is_preserved(self):
        """Transient PM locks may be root-owned and are recreated by Hermes."""
        locks = self.home / "cache/partials/.locks"
        locks.mkdir(parents=True)
        (locks / ("a" * 64)).write_bytes(b"")
        other = self.home / "cache/partials/download.part"
        other.write_bytes(b"recoverable partial")
        user_lock = self.home / "cache/other/.locks/user-data"
        user_lock.parent.mkdir(parents=True)
        user_lock.write_bytes(b"keep")
        name, _ = BACKUP.backup(self.home, self.output, 30)
        destination = self.root / "restore"
        destination.mkdir(mode=0o700)
        BACKUP.restore(self.output / name, destination)
        self.assertFalse((destination / "cache/partials/.locks").exists())
        self.assertEqual((destination / "cache/partials/download.part").read_bytes(),
                         b"recoverable partial")
        self.assertEqual((destination / "cache/other/.locks/user-data").read_bytes(), b"keep")

    def test_external_plugin_symlink_fails_without_publication(self):
        """An external user resource requires an explicit recovery plan."""
        plugin = self.home / "plugins/custom"
        plugin.mkdir(parents=True)
        (plugin / "dependency").symlink_to(self.root / "external")
        with self.assertRaisesRegex(ValueError, "outside the backup home"):
            BACKUP.backup(self.home, self.output, 30)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_snapshot_closes_connections_on_success_and_failure(self):
        """Release SQLite handles after successful and failed snapshots."""
        path = self.home / "state.db"
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE fixture (value TEXT)")
        connection.close()
        original = sqlite3.connect

        class FailedBackup(sqlite3.Connection):
            def backup(self, *args, **kwargs):
                raise sqlite3.OperationalError("fixture")

        for fail in (False, True):
            opened = []

            def connect(*args, **kwargs):
                if fail and not opened:
                    kwargs["factory"] = FailedBackup
                db = original(*args, **kwargs)
                opened.append(db)
                return db

            with mock.patch.object(BACKUP.sqlite3, "connect", side_effect=connect):
                output = self.root / ("fail.db" if fail else "ok.db")
                if fail:
                    with self.assertRaisesRegex(ValueError, "SQLite snapshot failed"):
                        BACKUP.snapshot_database(self.home, "state.db", output)
                else:
                    BACKUP.snapshot_database(self.home, "state.db", output)
            self.assertEqual(len(opened), 2)
            for db in opened:
                with self.assertRaises(sqlite3.ProgrammingError):
                    db.execute("SELECT 1")

    def test_sqlite_wal_snapshot(self):
        """Restore committed WAL data without copying live sidecars."""
        db = sqlite3.connect(self.home / "state.db")
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE fixture (value TEXT)")
        db.execute("INSERT INTO fixture VALUES ('committed')")
        db.commit()
        name, _ = BACKUP.backup(self.home, self.output, 30)
        destination = self.root / "restore"
        destination.mkdir(mode=0o700)
        BACKUP.restore(self.output / name, destination)
        self.assertFalse((destination / "state.db-wal").exists())
        with sqlite3.connect(destination / "state.db") as restored:
            self.assertEqual(restored.execute("SELECT * FROM fixture").fetchall(),
                             [("committed",)])
        restored.close()

    def test_multistep_snapshot_keeps_one_wal_generation(self):
        """A commit between page batches must not restart or mix the snapshot."""
        live = self.home / "state.db"
        writer = sqlite3.connect(live)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE fixture (value BLOB)")
        writer.execute("INSERT INTO fixture VALUES (zeroblob(1048576))")
        writer.commit()
        self.assertGreater(writer.execute("PRAGMA page_count").fetchone()[0], 128)
        snapshot = self.root / "snapshot.db"
        attempts = 0

        def clock():
            nonlocal attempts
            attempts += 1
            if attempts == 2:  # First progress callback after the initial deadline.
                writer.execute("INSERT INTO fixture VALUES ('new generation')")
                writer.commit()
            return attempts

        with mock.patch.object(BACKUP.time, "monotonic", side_effect=clock):
            BACKUP.snapshot_database(self.home, "state.db", snapshot)
        self.assertGreater(attempts, 2)
        self.assertEqual(writer.execute("SELECT COUNT(*) FROM fixture").fetchone()[0], 2)
        restored = sqlite3.connect(snapshot)
        self.addCleanup(restored.close)
        self.assertEqual(restored.execute("SELECT COUNT(*) FROM fixture").fetchone()[0], 1)

    def test_dormant_wal_database(self):
        """Snapshot a WAL-mode database after its sidecars have disappeared."""
        db = sqlite3.connect(self.home / "dormant.db")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE fixture (value TEXT)")
        db.execute("INSERT INTO fixture VALUES ('dormant')")
        db.commit()
        self.assertEqual(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        db.close()
        # Some SQLite builds retain empty WAL/SHM files after the last close.
        for suffix in ("-wal", "-shm"):
            Path(str(self.home / "dormant.db") + suffix).unlink(missing_ok=True)
        self.assertFalse((self.home / "dormant.db-wal").exists())
        name, _ = BACKUP.backup(self.home, self.output, 30)
        destination = self.root / "restore"
        destination.mkdir(mode=0o700)
        BACKUP.restore(self.output / name, destination)
        with sqlite3.connect(destination / "dormant.db") as restored:
            self.assertEqual(restored.execute("SELECT * FROM fixture").fetchall(),
                             [("dormant",)])
        restored.close()

    def test_private_inventory_is_narrow(self):
        """Stage only named records and the mobile key, never unrelated keys."""
        self.assertTrue(BACKUP.private_record("spawn-ledger.json.corrupt"))
        self.assertTrue(BACKUP.private_record(
            "profiles/delegation/logs/update_receipts/latest.json"
        ))
        self.assertFalse(BACKUP.private_record(".ssh/id_ed25519"))
        self.assertTrue(BACKUP.private_record(
            "plugin-data/hermes-mobile-push/preview_key"
        ))
        self.assertFalse(BACKUP.private_record("logs/update_receipts/secret.key"))
        self.assertFalse(BACKUP.private_record("profiles/../plugins/.install-metadata.json"))

    @unittest.skipUnless(os.geteuid() == 0, "root-owned staging requires root")
    def test_private_stage_preserves_original_metadata(self):
        """Stage only allowed root files and restore their original permissions."""
        source = self.home / "spawn-ledger.json.corrupt"
        source.write_bytes(b"private record")
        source.chmod(0o600)
        stage = self.root / "stage"
        stage.mkdir(mode=0o750)
        BACKUP.stage_private(self.home, stage)
        self.assertEqual((stage / source.name).read_bytes(), b"private record")
        self.assertFalse((stage / ".ssh").exists())
        with mock.patch.object(BACKUP, "private_stage", return_value=stage):
            name, _ = BACKUP.backup(self.home, self.output, 30, stage)
        destination = self.root / "restore"
        destination.mkdir(mode=0o700)
        BACKUP.restore(self.output / name, destination)
        restored = destination / source.name
        self.assertEqual(restored.read_bytes(), source.read_bytes())
        self.assertEqual(stat.S_IMODE(restored.stat().st_mode), 0o600)
        self.assertEqual(restored.stat().st_uid, source.stat().st_uid)


if __name__ == "__main__":
    unittest.main()
