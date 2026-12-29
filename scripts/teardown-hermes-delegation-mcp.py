#!/usr/bin/env python3
"""Remove the default PiServ delegation endpoint after authenticating its files."""

import argparse
import grp
import json
import os
import pathlib
import pwd
import stat
import subprocess
import tempfile

ROOT = pathlib.Path("/usr/local/libexec/hermes-agent")
MANAGED_DIR = pathlib.Path("/usr/local/lib/hermes-agent/delegation")
DELEGATION_HOME = pathlib.Path("/var/lib/hermes-agent/profiles/delegation")
STATE = ROOT / ".codex-hermes-delegation-mcp-state.json"
HOME = pathlib.Path("/var/lib/codex-hermes-delegate")
USER = "codex-hermes-delegate"
KEYS = HOME / ".ssh/authorized_keys"
WRAPPER = ROOT / "codex-delegation-mcp-ssh"
SUDOERS = pathlib.Path("/etc/sudoers.d/codex-hermes-delegate")
SSH = pathlib.Path("/etc/ssh/sshd_config.d/61-codex-hermes-delegate.conf")
SSH_MAIN = pathlib.Path("/etc/ssh/sshd_config")
CONVERSATION_SSH = SSH.parent / "60-codex-hermes-mcp.conf"
DENY = pathlib.Path("/etc/ssh/sshd_config.d/59-codex-hermes-delegate-teardown.conf")
ARTIFACTS = {
    WRAPPER: (0o755, b"# Managed by Ansible. This entry point"),
    SUDOERS: (0o440, b"# Managed by Ansible. Permit only the no-argument"),
    SSH: (0o644, b"# Managed by Ansible. Restrict this principal"),
    ROOT / "hermes-delegation-provider.py": (0o755, b'"""Bounded OpenAI credential broker and relay for delegated Hermes."""'),
    ROOT / "hermes-delegation-mcp.py": (0o755, b"Bounded stdio MCP adapter"),
    ROOT / "hermes-home-assistant-mcp-broker-supervisor.py": (
        0o755, b"Supervise independent credential brokers per delegation turn"
    ),
    MANAGED_DIR / "config.yaml": (
        0o640, b"# Managed by Ansible. Hermes delegation configuration"
    ),
    MANAGED_DIR / ".env": (0o640, b""),
}
HA_ARTIFACTS = {
    ROOT / "hermes-home-assistant-mcp-broker.py": (0o755, b"Proxy one stdio MCP"),
    ROOT / "hermes-home-assistant-mcp-broker-client.py": (0o755, b"Connect one unprivileged Hermes"),
    ROOT / "hermes-home-assistant-mcp-broker": (0o755, b"# Managed by Ansible. Called only"),
}
LEGACY_ARTIFACTS = {
    pathlib.Path("/usr/local/lib/hermes-agent/.hermes-delegation-config.yaml"): (
        0o640, b"# Managed by Ansible. Hermes delegation configuration"
    ),
}
LEGACY_SUDOERS = pathlib.Path("/etc/sudoers.d/hermes-home-assistant-mcp-broker")
DENY_CONTENT = (
    f"# Temporary delegation teardown drain.\nMatch User {USER}\n"
    "    ForceCommand /usr/bin/false\n    DisableForwarding yes\n"
    "    PermitTTY no\n    PermitUserRC no\n    X11Forwarding no\nMatch all\n"
)


def run(*args):
    """Run a local administrative command and require success."""
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def authenticate(path, mode, marker, group=0):
    """Require a canonical, single-linked root-owned managed regular file."""
    for parent in path.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(f"unsafe parent: {parent}")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or
            info.st_gid != group or stat.S_IMODE(info.st_mode) != mode or
            info.st_nlink != 1 or marker not in path.read_bytes()):
        raise RuntimeError(f"unexpected managed file: {path}")


def authenticate_ssh_context():
    """Prove the drain is parsed outside an unrelated SSH Match block."""
    authenticate(SSH_MAIN, stat.S_IMODE(SSH_MAIN.lstat().st_mode), b"")
    if SSH_MAIN.stat().st_mode & 0o022:
        raise RuntimeError("unsafe main SSH configuration")
    include = "include /etc/ssh/sshd_config.d/*.conf"
    lines = [line.strip().lower() for line in SSH_MAIN.read_text().splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    if (lines.count(include) != 1
            or any(line.split()[0] == "include" and line != include for line in lines)
            or any(line.split()[0] == "match" and line != "match all" for line in lines)):
        raise RuntimeError("unproven main SSH configuration context")
    # Authenticate every fragment, including symlinks, before trusting its context.
    for path in sorted(SSH.parent.glob("*.conf")):
        authenticate(path, stat.S_IMODE(path.lstat().st_mode), b"")
        if path.stat().st_mode & 0o022:
            raise RuntimeError("unsafe SSH configuration fragment")
        if path.name >= DENY.name:
            continue
        directives = [line.strip() for line in path.read_text().splitlines()
                      if line.strip() and not line.lstrip().startswith("#")]
        if any(line.split()[0].lower() == "include" for line in directives):
            raise RuntimeError("unproven preceding SSH include")
        matches = [line for line in directives if line.split()[0].lower() == "match"]
        if any(line.lower() != "match all" for line in matches):
            raise RuntimeError("unproven preceding SSH Match")


def conversation_policy():
    """Capture the existing conversation endpoint's effective SSH policy."""
    if not CONVERSATION_SSH.exists():
        return None
    effective = run("/usr/sbin/sshd", "-T",
                    "-C", "user=codex-hermes-mcp,addr=127.0.0.1,host=localhost")
    if "forcecommand /usr/bin/sudo -n /usr/local/libexec/hermes-agent/codex-mcp-ssh\n" not in effective:
        raise RuntimeError("unexpected conversation endpoint policy")
    return effective


def require_idle(account):
    """Refuse removal while an endpoint process or transient unit remains."""
    if subprocess.run(["/usr/bin/pgrep", "-u", str(account.pw_uid)], check=False, capture_output=True).returncode != 1:
        raise RuntimeError("delegation account has active processes")
    units = run("/usr/bin/systemctl", "list-units", "--all", "--no-legend",
                "--plain", "hermes-delegation-broker-*.service",
                "hermes-delegation-provider-*.service", "hermes-delegation-adapter-*.service")
    if units.strip():
        raise RuntimeError("delegation broker units remain")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="perform authenticated removal")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("root required")
    authenticate(STATE, 0o600, b"piserv-hermes-mcp-ssh-state-v1")
    state = json.loads(STATE.read_text())
    expected = {
        "schema": "piserv-hermes-mcp-ssh-state-v1", "phase": "active",
        "mcp_ssh_user": USER, "mcp_ssh_group": USER, "mcp_ssh_home": str(HOME),
        "authorized_keys_path": str(KEYS), "wrapper_path": str(WRAPPER),
        "sudoers_path": str(SUDOERS), "sshd_config_path": str(SSH),
    }
    if any(state.get(key) != value for key, value in expected.items()):
        raise RuntimeError("unsupported delegation lifecycle identity")
    account = pwd.getpwnam(USER)
    group = grp.getgrnam(USER)
    if (account.pw_uid == 0 or group.gr_gid == 0 or account.pw_gid != group.gr_gid
            or account.pw_dir != str(HOME) or account.pw_shell != "/bin/sh"
            or group.gr_mem or any(p.pw_gid == group.gr_gid and p.pw_name != USER
                                   for p in pwd.getpwall())):
        raise RuntimeError("unexpected account or group")
    for path in (HOME, HOME / ".ssh"):
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != account.pw_uid
                or info.st_gid != group.gr_gid or stat.S_IMODE(info.st_mode) != (0o750 if path == HOME else 0o700)
                or os.path.ismount(path)):
            raise RuntimeError(f"unexpected home directory: {path}")
    if set(HOME.iterdir()) != {HOME / ".ssh"} or set((HOME / ".ssh").iterdir()) != {KEYS}:
        raise RuntimeError("unexpected home contents")
    key = KEYS.lstat()
    if (not stat.S_ISREG(key.st_mode) or key.st_uid != account.pw_uid
            or key.st_gid != group.gr_gid or stat.S_IMODE(key.st_mode) != 0o600
            or key.st_nlink != 1):
        raise RuntimeError("unexpected authorized keys")
    installed = dict(ARTIFACTS)
    for path, spec in HA_ARTIFACTS.items():
        if path.exists() or path.is_symlink():
            installed[path] = spec
    for path, (mode, marker) in installed.items():
        authenticate(path, mode, marker, grp.getgrnam("hermes-agent").gr_gid if mode == 0o640 else 0)
    hermes_group = grp.getgrnam("hermes-agent").gr_gid
    managed_info = MANAGED_DIR.lstat()
    if (not stat.S_ISDIR(managed_info.st_mode) or managed_info.st_uid != 0
            or managed_info.st_gid != hermes_group
            or stat.S_IMODE(managed_info.st_mode) != 0o750
            or os.path.ismount(MANAGED_DIR)
            or set(MANAGED_DIR.iterdir()) != {MANAGED_DIR / "config.yaml", MANAGED_DIR / ".env"}):
        raise RuntimeError("unexpected delegation managed scope")
    installed_legacy_artifacts = []
    for path, (mode, marker) in LEGACY_ARTIFACTS.items():
        if path.exists() or path.is_symlink():
            authenticate(path, mode, marker, hermes_group)
            installed_legacy_artifacts.append(path)
    authenticate_ssh_context()
    if f"Match User {USER}" not in SSH.read_text() or f"ForceCommand /usr/bin/sudo -n {WRAPPER}" not in SSH.read_text():
        raise RuntimeError("unexpected SSH policy")
    if f'{USER} ALL=(root) NOPASSWD: {WRAPPER} ""' not in SUDOERS.read_text():
        raise RuntimeError("unexpected sudo policy")
    run("/usr/sbin/visudo", "-cf", str(SUDOERS))
    broker_sudoers = LEGACY_SUDOERS
    if broker_sudoers.exists() or broker_sudoers.is_symlink():
        authenticate(broker_sudoers, 0o440, b"hermes-agent ALL=(root) NOPASSWD:")
        if broker_sudoers.read_text().strip() != (
            "Defaults:hermes-agent !use_pty\n"
            f'hermes-agent ALL=(root) NOPASSWD: {ROOT}/hermes-home-assistant-mcp-broker ""'
        ):
            raise RuntimeError("unexpected legacy broker sudo policy")
        run("/usr/sbin/visudo", "-cf", str(broker_sudoers))
    run("/usr/sbin/sshd", "-t")
    conversation_before = conversation_policy()
    require_idle(account)
    if not args.execute:
        print("Authenticated default delegation artifacts; removal requires --execute")
        return
    if DENY.exists() or DENY.is_symlink():
        raise RuntimeError("teardown deny already exists; inspect before resuming")
    fd, temporary = tempfile.mkstemp(dir=DENY.parent, prefix=".delegation-deny-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(DENY_CONTENT)
        os.chmod(temporary, 0o644)
        os.link(temporary, DENY)
    finally:
        os.unlink(temporary)
    # Keep the deny in place on failure. A later invocation requires inspection.
    run("/usr/sbin/sshd", "-t")
    effective = run("/usr/sbin/sshd", "-T", "-C", f"user={USER},addr=127.0.0.1,host=localhost")
    if "forcecommand /usr/bin/false" not in effective:
        raise RuntimeError("teardown deny is not effective")
    if conversation_policy() != conversation_before:
        raise RuntimeError("conversation endpoint policy changed; deny remains installed")
    run("/usr/bin/systemctl", "reload", "ssh")
    # Refuse races with sessions accepted before the reload.
    import time
    for attempt in range(30):
        processes = run("/bin/ps", "-eo", "uid=,comm=,args=")
        if not any(len(line.split()) >= 2 and line.split()[0] == "0" and line.split()[1] in {"sshd-auth", "sshd", "sshd-session"} and ("[preauth]" in line or "[accepted]" in line)
                   for line in processes.splitlines()):
            break
        time.sleep(1)
    else:
        raise RuntimeError("SSH preauthentication children remain; deny remains installed")
    if any(line.split()[0] == str(account.pw_uid) or
           ("sshd" in line and f"{USER} " in line) or str(WRAPPER) in line
           for line in processes.splitlines() if line.split()):
        raise RuntimeError("active delegation session; deny remains installed")
    require_idle(account)
    KEYS.unlink()
    (HOME / ".ssh").rmdir()
    HOME.rmdir()
    run("/usr/sbin/userdel", USER)
    if any(g.gr_name == USER for g in grp.getgrall()):
        run("/usr/sbin/groupdel", USER)
    for path in installed:
        path.unlink()
    MANAGED_DIR.rmdir()
    for path in installed_legacy_artifacts:
        path.unlink()
    if broker_sudoers.exists():
        broker_sudoers.unlink()
    run("/usr/sbin/sshd", "-t")
    if conversation_policy() != conversation_before:
        raise RuntimeError("conversation endpoint policy changed; deny remains installed")
    run("/usr/bin/systemctl", "reload", "ssh")
    DENY.unlink()
    run("/usr/sbin/sshd", "-t")
    run("/usr/bin/systemctl", "reload", "ssh")
    STATE.unlink()
    print(f"Delegation endpoint removed; persistent state retained at {DELEGATION_HOME}")


if __name__ == "__main__":
    main()
