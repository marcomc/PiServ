"""Regression tests for the target-side managed path inspection."""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HELPER = Path(__file__).resolve().parents[1] / "files" / "inspect-managed-paths.py"
SPEC = importlib.util.spec_from_file_location("managed_paths", HELPER)
paths = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(paths)


class IdentityTests(unittest.TestCase):
    def test_device_is_part_of_inode_identity(self):
        with patch.object(paths.os, "lstat") as stat:
            stat.return_value.st_dev = 4
            stat.return_value.st_ino = 7
            self.assertEqual(paths.inode("leaf"), (4, 7))
            stat.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                paths.inode("leaf")

    def test_partial_or_malformed_realpath_output_fails_closed(self):
        for result in (b"", b"/one\0", b"/one\0/two", b"/one\0\0"):
            with (
                self.subTest(result=result),
                patch.object(paths.subprocess, "check_output", return_value=result),
                self.assertRaises(ValueError),
            ):
                paths.canonical_paths(["/one", "/two"])


@unittest.skipUnless(sys.platform == "linux", "requires GNU realpath on the target")
class ManagedPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.link = base / "bin" / "codex"
        self.link.parent.mkdir()
        self.marker = base / "bin" / "marker"
        self.target = base / "versions" / "1" / "codex"
        self.target.parent.mkdir(parents=True)
        self.staging = base / "versions.staging"
        self.root = base / "versions"
        self.extra = base / "other"

    def check_paths(self, *extra, core=None):
        return paths.inspect(
            str(self.link),
            str(self.marker),
            str(self.target),
            [str(self.root)],
            str(self.staging),
            [str(p) for p in (self.link, self.marker, self.target, *extra)],
            core=core,
        )

    def test_missing_outputs_and_only_the_declared_symlink_pair(self):
        self.assertTrue(all(self.check_paths().values()))
        self.link.symlink_to(self.target)
        self.assertTrue(all(self.check_paths().values()))
        self.target.touch()
        self.assertTrue(all(self.check_paths().values()))
        self.extra.symlink_to(self.target)
        self.assertFalse(self.check_paths(self.extra)["distinct_outputs"])
        self.assertFalse(self.check_paths(self.link)["distinct_outputs"])

    def test_symlink_parents_and_missing_leaf_aliases(self):
        self.extra.symlink_to(self.link.parent)
        self.assertFalse(self.check_paths(self.extra / "marker")["distinct_outputs"])
        self.link = self.extra / "codex"
        self.assertFalse(self.check_paths()["canonical_parent"])

    def test_hard_links_include_staging_and_exclude_missing_paths(self):
        self.target.touch()
        self.extra.hardlink_to(self.target)
        self.assertFalse(self.check_paths(self.extra)["distinct_output_inodes"])
        self.staging.hardlink_to(self.target)
        self.assertFalse(self.check_paths()["distinct_staging_inode"])

    def test_containment_is_component_aware_and_bidirectional(self):
        self.assertTrue(all(self.check_paths(self.extra).values()))
        self.assertFalse(
            self.check_paths(self.staging / "child")["staging_outside_outputs"]
        )
        self.assertFalse(
            self.check_paths(self.staging.parent)["staging_outside_outputs"]
        )
        self.root = self.staging / "nested"
        self.assertFalse(self.check_paths()["staging_outside_roots"])
        self.root = self.link
        self.assertFalse(self.check_paths()["link_outside_roots"])

    def test_core_must_be_separate_even_with_uncreated_children(self):
        self.assertTrue(all(self.check_paths(core=str(self.extra)).values()))
        for path in (self.root, self.root.parent, self.target.parent, self.staging, self.link.parent):
            self.assertFalse(self.check_paths(core=str(path))["separate_core"])
        self.assertFalse(self.check_paths(self.extra / "child", core=str(self.extra))["separate_core"])
        self.extra.symlink_to(self.root)
        self.assertFalse(self.check_paths(core=str(self.extra))["separate_core"])

    def test_newlines_do_not_shift_realpath_results(self):
        name = os.fspath(self.extra) + "\n"
        self.assertTrue(all(self.check_paths(self.extra, name).values()))
        self.assertFalse(self.check_paths(name, name)["distinct_outputs"])


if __name__ == "__main__":
    unittest.main()
