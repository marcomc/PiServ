"""Exercise credential selection, concurrency and interrupted publication as root in Docker."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import patch

spec = spec_from_file_location(
    "credentials", Path(__file__).parents[1] / "files/credentials.py"
)
credentials = module_from_spec(spec)
spec.loader.exec_module(credentials)


@unittest.skipUnless(
    os.getuid() == 0 and Path("/.dockerenv").exists(), "Use a disposable container"
)
class Credentials(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.password = self.root / ".hermes-webui-password"
        self.env = self.root / ".env"

    def reconcile(self, password="", rotate=False, check=False):
        return credentials.reconcile(
            self.root,
            rotate=rotate,
            check=check,
            password=password,
            environment="A=B\n",
        )

    def test_concurrent_first_run_and_rotate(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(self.reconcile, ["first", "second"]))
            self.assertCountEqual(outcomes, [True, False])
            self.assertEqual(
                self.password.read_text().strip(),
                ["first", "second"][outcomes.index(True)],
            )
            normal = pool.submit(self.reconcile, "ignored")
            rotation = pool.submit(self.reconcile, "rotated", rotate=True)
            self.assertFalse(normal.result())
            self.assertTrue(rotation.result())
        self.assertEqual(self.env.read_text(), "A=B\nHERMES_WEBUI_PASSWORD=rotated\n")
        self.assertEqual(self.password.read_text(), "rotated\n")

    def test_timeout_and_reacquisition(self):
        first, second = [os.open(self.root, os.O_RDONLY) for _ in range(2)]
        self.addCleanup(os.close, second)
        try:
            credentials.lock(first)
            with self.assertRaises(TimeoutError):
                credentials.lock(second, timeout=0.01)
        finally:
            os.close(first)
        credentials.lock(second, timeout=0.01)

    def test_preview_rotation_and_idempotence(self):
        self.assertTrue(self.reconcile(check=True))
        self.assertFalse(self.password.exists())
        self.assertTrue(self.reconcile())
        original = self.password.read_bytes()
        inode = self.password.stat().st_ino
        self.assertTrue(self.reconcile(rotate=True, check=True))
        self.assertFalse(self.reconcile("ignored"))
        self.assertEqual(self.password.stat().st_ino, inode)
        self.assertTrue(self.reconcile(rotate=True))
        self.assertNotEqual(self.password.read_bytes(), original)
        self.assertIn(self.password.read_bytes(), self.env.read_bytes())

    def test_resume_between_atomic_writes(self):
        self.reconcile("previous")
        publish = credentials.publish

        def interrupted(path, content, directory):
            if path == self.env:
                raise InterruptedError
            publish(path, content, directory)

        with (
            patch.object(credentials, "publish", interrupted),
            self.assertRaises(InterruptedError),
        ):
            self.reconcile("replacement", rotate=True)
        self.assertTrue(self.reconcile())
        self.assertEqual(
            self.env.read_text(), "A=B\nHERMES_WEBUI_PASSWORD=replacement\n"
        )
        self.assertFalse(self.reconcile())

    def test_reject_aliases_before_rotation(self):
        self.reconcile("preserved")
        self.env.unlink()
        self.env.hardlink_to(self.password)
        with self.assertRaises(ValueError):
            self.reconcile("unsafe", rotate=True)
        self.assertEqual(self.password.read_text(), "preserved\n")

    def test_reject_multiline_and_missing_credential(self):
        with self.assertRaises(ValueError):
            self.reconcile("one\ntwo")
        self.reconcile()
        self.password.unlink()
        with self.assertRaises(ValueError):
            self.reconcile()
        self.assertTrue(self.reconcile(rotate=True))
