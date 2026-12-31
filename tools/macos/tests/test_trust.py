"""Check fingerprint, snapshot, and existing trust preservation."""

import importlib.util
import io
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "hermes_trust.py"
SPEC = importlib.util.spec_from_file_location("hermes_trust", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
PEM = b"-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n"


class CertificateTests(unittest.TestCase):
    def test_invalid_hostname_does_not_run_a_request(self):
        for hostname in ("expected.example@other.example", "example.com..", "example..test", "-bad.example"):
            with self.subTest(hostname=hostname):
                with mock.patch.dict(os.environ, {"HERMES_DESKTOP_HOST": hostname}):
                    with mock.patch.object(sys, "argv", [str(SCRIPT), "test"]):
                        with mock.patch.object(MODULE.subprocess, "check_output") as request:
                            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                                MODULE.main()
                            request.assert_not_called()

    def test_valid_hostname_and_rooted_hostname_are_accepted(self):
        for hostname in ("example.test", "example.test."):
            with self.subTest(hostname=hostname):
                with mock.patch.dict(os.environ, {"HERMES_DESKTOP_HOST": hostname}):
                    with mock.patch.object(sys, "argv", [str(SCRIPT), "test"]):
                        with mock.patch.object(MODULE.subprocess, "check_output", return_value="200") as request:
                            MODULE.main()
                            self.assertIn("https://" + hostname + "/api/health", request.call_args.args[0])

    def test_invalid_fingerprint_and_bundle_cannot_change_trust(self):
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "cert.pem"
            for value, data in (("", PEM), ("aa" * 32, PEM), ("bb" * 32, PEM + PEM)):
                with self.subTest(value=value, bundle=data != PEM):
                    cert.write_bytes(data)
                    with mock.patch.dict(os.environ, {"HERMES_CERT_SHA256": value, "HERMES_CERT": str(cert),
                                                      "HERMES_DESKTOP_HOST": "example.test"}):
                        with mock.patch.object(sys, "argv", [str(SCRIPT), "install"]):
                            with mock.patch.object(MODULE, "fingerprint", return_value="BB" * 32):
                                with mock.patch.object(MODULE.subprocess, "run") as mutation:
                                    with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                                        MODULE.main()
                                    mutation.assert_not_called()

    def test_removal_preserves_other_policies_and_uses_verified_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "cert.pem"
            cert.write_bytes(PEM)
            calls = []
            settings = [{"kSecTrustSettingsPolicy": b"policy", "kSecTrustSettingsPolicyName": "sslServer"}]

            def run(args, **_kwargs):
                calls.append(args)
                if args[1] == "trust-settings-export":
                    cert.write_bytes(b"replaced after verification")
                    Path(args[-1]).write_bytes(plistlib.dumps({"trustList": {"CC" * 20: {"trustSettings": settings}}}))
                elif args[1] == "remove-trusted-cert":
                    self.assertNotEqual(args[-1], str(cert))
                    self.assertEqual(Path(args[-1]).read_bytes(), PEM)
                return mock.Mock(returncode=0)

            with mock.patch.object(MODULE, "fingerprint", side_effect=["BB" * 32, "CC" * 20]):
                with mock.patch.object(MODULE.subprocess, "run", side_effect=run):
                    MODULE.mutate("remove", cert, "bb" * 32, "example.test", Path(directory))
            self.assertEqual(calls[-1][:2], ["/usr/bin/security", "remove-trusted-cert"])
            self.assertNotIn("-d", calls[-1])
            cert.write_bytes(PEM)
            settings.append({"kSecTrustSettingsPolicyName": "other"})
            calls.clear()
            with mock.patch.object(MODULE, "fingerprint", side_effect=["BB" * 32, "CC" * 20]):
                with mock.patch.object(MODULE.subprocess, "run", side_effect=run):
                    with self.assertRaises(ValueError):
                        MODULE.mutate("remove", cert, "bb" * 32, "example.test", Path(directory))
            self.assertEqual(len(calls), 1)

    def test_empty_trust_domain_allows_install_but_other_failures_do_not(self):
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "cert.pem"
            cert.write_bytes(PEM)
            for error, succeeds in (("SecTrustSettingsCreateExternalRepresentation: -25263", True),
                                    ("keychain unavailable", False),
                                    ("cannot write /tmp/-25263/file", False)):
                calls = []

                def run(args, **_kwargs):
                    calls.append(args)
                    if args[1] == "trust-settings-export":
                        return mock.Mock(returncode=1, stderr=error)
                    return mock.Mock(returncode=0)

                with self.subTest(error=error):
                    with mock.patch.object(MODULE, "fingerprint", side_effect=["BB" * 32, "CC" * 20]):
                        with mock.patch.object(MODULE.subprocess, "run", side_effect=run):
                            if succeeds:
                                MODULE.mutate("install", cert, "bb" * 32, "example.test", Path(directory))
                            else:
                                with self.assertRaises(ValueError):
                                    MODULE.mutate("install", cert, "bb" * 32, "example.test", Path(directory))
                    self.assertEqual(any(c[1] == "add-trusted-cert" for c in calls), succeeds)


if __name__ == "__main__":
    unittest.main()
