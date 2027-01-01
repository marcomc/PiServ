#!/usr/bin/env python3
"""Manage the signed Hermes Desktop launcher without replacing user files."""

import argparse
import os
from pathlib import Path
import subprocess

from hermes_cli import read_regular, require_home_parent, write_atomic

SOURCE = Path(__file__).with_name("hermes-desktop-system-trust.command")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "status", "remove", "check-install", "check-remove"))
    args = parser.parse_args()
    home = Path.home()
    target = home / "Applications/Hermes Agent (System Trust).command"
    try:
        require_home_parent(target, home)
        source = SOURCE.read_bytes()
        previous = read_regular(target)
        if previous is not None and previous != source:
            raise ValueError("Existing launcher differs; preserve it and review manually")
        if args.action in ("install", "check-install"):
            subprocess.run([str(SOURCE), "--check"], check=True, stdout=subprocess.DEVNULL)
            if previous is not None and not os.access(target, os.X_OK):
                raise ValueError("Existing launcher is not executable")
            if args.action == "check-install":
                return
            if previous is None:
                write_atomic(target, source, None, 0o755)
            print("Hermes launcher installed")
        elif args.action == "status":
            if previous is None or not os.access(target, os.X_OK):
                raise ValueError("Hermes launcher is missing or not executable")
            subprocess.run([str(target), "--check"], check=True)
        elif args.action == "remove":
            if previous is not None:
                if read_regular(target) != previous:
                    raise ValueError("Launcher changed during removal")
                target.unlink()
            print("Hermes launcher removed or already absent")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
