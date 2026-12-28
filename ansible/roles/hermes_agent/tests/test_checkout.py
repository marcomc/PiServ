"""Exercise checkout authentication with real Git and isolated root-owned files."""

import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

VALIDATOR = Path(__file__).resolve().parents[1] / "files/validate-checkout.py"
validate = runpy.run_path(str(VALIDATOR))["validate"]
ORIGIN = "https://example.invalid/agent.git"


@unittest.skipUnless(
    sys.platform == "linux" and os.geteuid() == 0, "requires root on Linux"
)
class CheckoutTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(dir="/root")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "agent"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", ORIGIN)
        self.source = self.root / "pkg/entry.py"
        self.source.parent.mkdir()
        self.source.write_bytes(b"one\n")
        self.marker = self.root / ".lazy-refresh-incomplete"
        self.marker.touch()
        self.git("add", ".")
        self.commit("Initial")
        self.revision = self.git("rev-parse", "HEAD")
        self.meta = self.root / ".git"
        self.config = self.meta / "config"

    def git(self, *args):
        return subprocess.check_output(
            ["/usr/bin/git", *args], cwd=self.root, text=True
        ).strip()

    def commit(self, message):
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            message,
        )

    def reject_before_git(self):
        with (
            patch("subprocess.check_output") as command,
            self.assertRaises(SystemExit) as failure,
        ):
            validate(self.root, ORIGIN)
        command.assert_not_called()
        self.assertEqual(failure.exception.code, 1)

    def test_untrusted_files_are_rejected_before_first_git_command(self):
        for path in (
            self.config,
            self.meta / "index",
            self.meta / "objects",
            self.root.parent,
        ):
            with self.subTest(path=path):
                os.chown(path, 65534, -1)
                self.reject_before_git()
                os.chown(path, 0, -1)
        self.config.chmod(0o664)
        self.reject_before_git()

    def test_no_aliases_or_special_files_in_metadata(self):
        extra = self.meta / "nested"
        os.link(self.config, self.root / "config-copy")
        self.reject_before_git()
        (self.root / "config-copy").unlink()
        extra.symlink_to(self.root)
        self.reject_before_git()
        extra.unlink()
        os.mkfifo(extra)
        self.reject_before_git()

    def test_redirects_and_hooks_are_forbidden_even_when_owned_by_root(self):
        for name in ("commondir", "objects/info/alternates", "hooks/post-checkout"):
            with self.subTest(name=name):
                target = self.meta / name
                target.touch()
                self.reject_before_git()
                target.unlink()

    def test_unsupported_settings_stop_at_the_isolated_config_reader(self):
        clean = self.config.read_bytes()
        for key in (
            "include.path",
            "core.fsmonitor",
            "core.hooksPath",
            "filter.test.clean",
        ):
            with self.subTest(key=key):
                self.git("config", key, "/dev/null")
                with (
                    patch(
                        "subprocess.check_output", wraps=subprocess.check_output
                    ) as command,
                    self.assertRaises(SystemExit) as failure,
                ):
                    validate(self.root, ORIGIN)
                self.assertEqual(failure.exception.code, 1)
                command.assert_called_once()
                self.assertEqual(command.call_args.kwargs["cwd"], "/")
                self.assertIn("--no-includes", command.call_args.args[0])
                self.config.write_bytes(clean)

    def test_partial_clone_and_line_endings_leave_the_index_untouched(self):
        (self.root / ".gitattributes").write_bytes(b"*.py text eol=crlf\n")
        self.git("add", ".gitattributes")
        self.commit("Checkout attributes")
        self.git("config", "core.repositoryformatversion", "1")
        self.git("config", "remote.origin.promisor", "true")
        self.git("config", "remote.origin.partialclonefilter", "blob:none")
        self.git("config", "maintenance.commit-graph.enabled", "false")
        self.source.write_bytes(b"one\r\n")
        self.marker.unlink()
        index = self.meta / "index"
        before = index.read_bytes(), index.stat().st_mtime_ns
        with patch.dict(os.environ, GIT_DIR="/dev/null", GIT_CONFIG_GLOBAL="/dev/null"):
            actual = validate(self.root, ORIGIN)
        self.assertEqual(actual, self.git("rev-parse", "HEAD"))
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)

    def test_same_size_edit_with_retained_timestamp_is_rejected(self):
        self.assertEqual(validate(self.root, ORIGIN), self.revision)
        before = self.source.stat()
        self.source.write_bytes(b"two\n")
        os.utime(self.source, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(SystemExit) as failure:
            validate(self.root, ORIGIN)
        self.assertEqual(failure.exception.code, 3)

    def test_parent_links_and_marker_replacement_are_rejected(self):
        self.marker.unlink()
        self.marker.symlink_to(self.source)
        with self.assertRaises(SystemExit):
            validate(self.root, ORIGIN)
        self.marker.unlink()
        target = self.root / "renamed"
        self.source.parent.rename(target)
        self.source.parent.symlink_to(target)
        with self.assertRaises(SystemExit):
            validate(self.root, ORIGIN)
