"""Exercise the rotation's actual flock and readiness command on Linux."""

import array
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile

import yaml


def main():
    role = Path(__file__).resolve().parents[1] / "roles/hermes_agent/tasks"
    tasks = yaml.safe_load((role / "rotate-dashboard.yml").read_text())
    task = next(
        entry for entry in tasks
        if entry["name"] == "Acquire the dashboard rotation lock in a transient service"
    )
    argv = task["ansible.builtin.command"]["argv"]
    command = argv[argv.index("/usr/bin/flock"):]
    with tempfile.TemporaryDirectory(prefix="hermes-lock-test-") as directory:
        lock = str(Path(directory) / "lock")
        command = [
            lock if arg == "{{ hermes_agent_dashboard_rotation_lock_file }}" else arg
            for arg in command
        ]
        address = str(Path(directory) / "notify")
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
            receiver.bind(address)
            receiver.settimeout(10)
            env = dict(os.environ, NOTIFY_SOCKET=address)
            holder = subprocess.Popen(
                command, env=env, start_new_session=True, umask=0o077
            )
            try:
                while True:
                    message, ancillary, _, _ = receiver.recvmsg(
                        4096, socket.CMSG_SPACE(16 * array.array("i").itemsize)
                    )
                    for level, kind, data in ancillary:
                        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                            descriptors = array.array("i")
                            descriptors.frombytes(data[:len(data) - len(data) % descriptors.itemsize])
                            for descriptor in descriptors:
                                os.close(descriptor)
                    if b"READY=1" in message:
                        break
                assert holder.poll() is None
                competing = subprocess.run(command, env=env, timeout=10, check=False)
                assert competing.returncode != 0, "A second holder acquired the lock"
            finally:
                os.killpg(holder.pid, signal.SIGTERM)
                holder.wait(timeout=10)
            subprocess.run(
                ["/usr/bin/flock", "--nonblock", lock, "/usr/bin/true"],
                check=True, timeout=10,
            )
    print("Rotation lock readiness, contention, and release passed.")


if __name__ == "__main__":
    main()
