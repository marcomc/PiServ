#!/usr/bin/env python3
"""Manage user-level trust for an independently verified Desktop certificate."""

import argparse
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile


def fingerprint(cert, algorithm):
    output = subprocess.check_output(
        ["/usr/bin/openssl", "x509", "-in", str(cert), "-noout", "-fingerprint", algorithm],
        text=True,
    )
    return output.strip().split("=", 1)[-1].replace(":", "").upper()


def mutate(action, cert, expected, host, home):
    pem = cert.read_bytes()
    if not re.fullmatch(
        rb"\s*-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----\s*", pem,
    ):
        raise ValueError("Expected exactly one PEM certificate")
    with tempfile.TemporaryDirectory(prefix="piserv-cert-") as directory:
        snapshot = Path(directory) / "certificate.pem"
        snapshot.write_bytes(pem)
        snapshot.chmod(0o600)
        if fingerprint(snapshot, "-sha256") != expected.upper():
            raise ValueError("Certificate fingerprint does not match the verified value")
        key = fingerprint(snapshot, "-sha1")
        exported = Path(directory) / "trust.plist"
        result = subprocess.run(["/usr/bin/security", "trust-settings-export", str(exported)],
                                check=False, capture_output=True, text=True)
        if result.returncode:
            diagnostic = result.stderr.strip()
            empty_domain = (diagnostic.startswith("SecTrustSettingsCreateExternalRepresentation:")
                            and (re.search(r"(?<!\d)-25263(?!\d)", diagnostic)
                                 or diagnostic.endswith("No Trust Settings were found.")))
            if not empty_domain:
                raise ValueError("Unable to inspect user trust settings")
            existing = None
        else:
            with exported.open("rb") as stream:
                existing = plistlib.load(stream).get("trustList", {}).get(key)
        if action == "install":
            if existing is not None:
                verified = subprocess.run(
                    ["/usr/bin/security", "verify-cert", "-L", "-R", "offline", "-c", str(snapshot),
                     "-p", "ssl", "-n", host], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    check=False,
                )
                if verified.returncode:
                    raise ValueError("Existing user trust differs; preserve it and review manually")
                print("Existing certificate trust is valid; unchanged")
                return
            subprocess.run(["/usr/bin/security", "add-trusted-cert", "-r", "trustRoot", "-p", "ssl",
                            "-k", str(home / "Library/Keychains/login.keychain-db"), str(snapshot)], check=True)
        elif existing is None:
            print("No user trust for this certificate")
        else:
            settings = existing.get("trustSettings", [])
            if (len(settings) != 1 or set(settings[0]) != {"kSecTrustSettingsPolicy", "kSecTrustSettingsPolicyName"}
                    or settings[0]["kSecTrustSettingsPolicyName"] != "sslServer"):
                raise ValueError("Existing user trust has additional policies; preserve it and review manually")
            subprocess.run(["/usr/bin/security", "remove-trusted-cert", str(snapshot)], check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "status", "test", "remove"))
    args = parser.parse_args()
    home = Path.home()
    cert = Path(os.environ.get("HERMES_CERT", str(home / ".config/hermes-piserv/desktop-lan.pem")))
    host = os.environ.get("HERMES_DESKTOP_HOST", "")
    try:
        if args.action != "remove" and not host:
            raise ValueError("Set HERMES_DESKTOP_HOST to the verified Desktop hostname")
        if host:
            labels = host.removesuffix(".").split(".")
            if (len(host) > 253 or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                                           for label in labels)):
                raise ValueError("HERMES_DESKTOP_HOST must be a DNS hostname")
        if args.action in ("install", "remove"):
            expected = os.environ.get("HERMES_CERT_SHA256", "").replace(":", "").lower()
            if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
                raise ValueError("Set HERMES_CERT_SHA256 to the independently verified certificate fingerprint")
            mutate(args.action, cert, expected, host, home)
        elif args.action == "status":
            subprocess.run(["/usr/bin/security", "verify-cert", "-L", "-R", "offline", "-c", str(cert),
                            "-p", "ssl", "-n", host], check=True)
        else:
            code = subprocess.check_output(
                ["/usr/bin/curl", "-q", "--noproxy", "*", "--fail", "--silent", "--show-error",
                 "--connect-timeout", "5", "--max-time", "10", "--output", "/dev/null",
                 "--write-out", "%{http_code}", "https://" + host + "/api/health"], text=True,
            )
            if code != "200":
                raise ValueError(f"Hermes Desktop health returned HTTP {code}")
            print("Hermes Desktop HTTPS is reachable with verified TLS")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
