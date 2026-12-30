#!/usr/bin/env python3
"""Exercise the rendered SSH wrapper in a disposable systemd container."""
import json
import os
from pathlib import Path
import re
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

REPOSITORY = Path(__file__).resolve().parents[2]
TEMPLATE = REPOSITORY / "ansible/playbooks/templates/hermes-delegation-mcp-ssh-wrapper.sh.j2"


def command(*args, check=True, **kwargs):
    return subprocess.run(args, check=check, text=True, **kwargs)


def run_isolated():
    """Create and remove only this test's named ARM64 systemd container."""
    if os.environ.get("PISERV_ISOLATED_SYSTEMD_FIXTURE") != "1":
        raise SystemExit("Set PISERV_ISOLATED_SYSTEMD_FIXTURE=1 to run this disposable fixture")
    name = "piserv-gateway-signal-" + uuid.uuid4().hex[:12]
    image = os.environ.get("PISERV_SYSTEMD_FIXTURE_IMAGE", "piserv-hermes-fixture:local")
    created = False
    try:
        command("docker", "run", "--rm", "--name", name, "--network", "none", "--privileged",
                "--cgroupns=private", "--tmpfs", "/run", "--tmpfs", "/run/lock",
                "-v", "/sys/fs/cgroup:/sys/fs/cgroup:rw",
                "-v", f"{REPOSITORY}:/work:ro", "-w", "/work", "-d", image,
                stdout=subprocess.DEVNULL)
        created = True
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = command("docker", "exec", name, "systemctl", "show",
                            "--property=Version", "--value",
                            check=False, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
            if state.returncode == 0:
                break
            time.sleep(.25)
        else:
            raise RuntimeError("The isolated systemd fixture did not start")
        architecture = command("docker", "exec", name, "uname", "-m", capture_output=True)
        print(f"SYSTEMD_FIXTURE architecture: {architecture.stdout.strip()}", flush=True)
        command("docker", "exec", "-e", "PISERV_ISOLATED_SYSTEMD_FIXTURE=1", name,
                "python3", "/work/scripts/tests/test-hermes-delegation-systemd.py",
                "--inside-container")
        for fixture in ("test-hermes-delegation-adapter-check.yml",
                        "test-hermes-delegation-paths.yml"):
            args = ["docker", "exec", "-w", "/work", name, "ansible-playbook",
                    "-i", "localhost,", "-c", "local"]
            if fixture.endswith("adapter-check.yml"):
                args.append("--check")
            args.append("/work/ansible/tests/" + fixture)
            result = command(*args, capture_output=True)
            print(f"SYSTEMD_FIXTURE {fixture}: PASS")
            print("\n".join(result.stdout.strip().splitlines()[-2:]))
    finally:
        if created:
            command("docker", "stop", "-t", "5", name, check=False,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class WrapperTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="piserv-signal-")
        self.root = Path(self.temp.name)
        (self.root / "workspace").mkdir()
        self.fixture = self.root / "service.py"
        self.marker = self.root / "pids.json"

    def tearDown(self):
        self.temp.cleanup()

    def create_wrapper(self, mode, runtime=60):
        self.fixture.write_text(
            "import json,os,signal,subprocess,sys,time\n"
            f"mode={mode!r}; marker={str(self.marker)!r}\n"
            "if mode=='stubborn':\n"
            " signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
            " child=subprocess.Popen([sys.executable,'-c',"
            "'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(120)'])\n"
            "else: child=None\n"
            "with open(marker,'w') as f: json.dump([os.getpid(),child.pid if child else None],f)\n"
            "print('READY',flush=True)\n"
            "if mode=='stubborn':\n"
            " while True: time.sleep(1)\n"
            "for line in sys.stdin:\n"
            " print('ECHO:'+line.strip(),flush=True)\n")
        values = {
            "hermes_agent_user": "root",
            "hermes_agent_group": "root",
            "hermes_agent_home": str(self.root),
            "hermes_agent_managed_dir": str(self.root),
            "hermes_agent_codex_home": str(self.root),
            "piserv_hermes_delegation_mcp_runtime_max_seconds": str(runtime),
            "piserv_hermes_delegation_mcp_terminate_grace_seconds": "2",
            "piserv_hermes_delegation_mcp_memory_max_bytes": "268435456",
            "piserv_hermes_delegation_mcp_limit_as_bytes": "268435456",
            "piserv_hermes_delegation_mcp_python_path": "/usr/bin/python3",
            "piserv_hermes_delegation_mcp_adapter_path": str(self.fixture),
        }
        def substitute(match):
            expression = match.group(1).strip()
            if expression == "(hermes_agent_home ~ '/workspace') | quote":
                return shlex.quote(str(self.root / "workspace"))
            if expression == "piserv_hermes_delegation_mcp_terminate_grace_seconds | int + 2":
                return str(int(values["piserv_hermes_delegation_mcp_terminate_grace_seconds"]) + 2)
            name = expression.split("|")[0].strip()
            return shlex.quote(values[name]) if "| quote" in expression else values[name]
        rendered = re.sub(r"{{\s*(.*?)\s*}}", substitute, TEMPLATE.read_text())
        self.wrapper = self.root / "wrapper.sh"
        self.wrapper.write_text(rendered)

    def start(self):
        process = subprocess.Popen(["/bin/sh", str(self.wrapper)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.terminate, process)
        deadline = time.monotonic() + 10
        while not self.marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                self.fail(f"wrapper exited early: {process.stderr.read().decode()}")
            time.sleep(.025)
        self.assertTrue(self.marker.exists(), "service did not start")
        self.assertTrue(select.select([process.stdout], [], [], 5)[0], "no stdio readiness")
        self.assertEqual(process.stdout.readline(), b"READY\n")
        return process

    @staticmethod
    def terminate(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream and not stream.closed:
                try:
                    stream.close()
                except BrokenPipeError:
                    pass

    def assert_unit_stopped(self, process, pids):
        unit = f"hermes-delegation-mcp-{process.pid}.service"
        result = command("systemctl", "show", unit, "-p", "ActiveState", "--value",
                         check=False, capture_output=True)
        self.assertNotIn(result.stdout.strip(), ("active", "activating", "deactivating"))
        for pid in pids:
            if pid is not None:
                self.assertFalse(Path(f"/proc/{pid}").exists(), f"process {pid} survived")

    def test_stdio_disconnect_exits_and_cleans_unit(self):
        self.create_wrapper("echo")
        process = self.start()
        pids = json.loads(self.marker.read_text())
        process.stdin.write(b"hello from client\n")
        process.stdin.flush()
        self.assertTrue(select.select([process.stdout], [], [], 5)[0])
        self.assertEqual(process.stdout.readline(), b"ECHO:hello from client\n")
        process.stdin.close()
        self.assertEqual(process.wait(timeout=10), 0)
        self.assert_unit_stopped(process, pids)

    def test_term_and_hup_stop_stubborn_control_group(self):
        for sig, expected in ((signal.SIGTERM, 143), (signal.SIGHUP, 129),
                              (signal.SIGINT, 130)):
            with self.subTest(signal=sig):
                self.marker.unlink(missing_ok=True)
                self.create_wrapper("stubborn")
                process = self.start()
                pids = json.loads(self.marker.read_text())
                unit = f"hermes-delegation-mcp-{process.pid}.service"
                prop = command("systemctl", "show", unit, "-p", "TimeoutStopUSec",
                               "--value", capture_output=True).stdout.strip()
                self.assertEqual(prop, "4s")
                started = time.monotonic()
                process.send_signal(sig)
                time.sleep(.3)
                # Repeated disconnect signals during systemd's stop timeout
                # must not bypass cleanup or the escalation to SIGKILL.
                process.send_signal(sig)
                self.assertEqual(process.wait(timeout=12), expected)
                elapsed = time.monotonic() - started
                self.assertGreaterEqual(elapsed, 3.5, "stop did not exercise SIGKILL escalation")
                self.assertLess(elapsed, 10)
                self.assert_unit_stopped(process, pids)

    def test_abrupt_launcher_loss_cleans_unit(self):
        self.create_wrapper("stubborn")
        process = self.start()
        pids = json.loads(self.marker.read_text())
        # Kill the systemd-run child as can happen after a transport failure;
        # the wrapper's normal wait path must still stop the entire unit.
        result = command("pgrep", "-P", str(process.pid), "systemd-run", capture_output=True)
        launcher = int(result.stdout.strip().splitlines()[0])
        os.kill(launcher, signal.SIGKILL)
        self.assertNotEqual(process.wait(timeout=12), 0)
        self.assert_unit_stopped(process, pids)

    def test_killed_wrapper_runtime_limit_cleans_orphan(self):
        self.create_wrapper("stubborn", runtime=3)
        process = self.start()
        pids = json.loads(self.marker.read_text())
        unit = f"hermes-delegation-mcp-{process.pid}.service"
        prop = command("systemctl", "show", unit, "-p", "RuntimeMaxUSec",
                       "--value", capture_output=True).stdout.strip()
        self.assertEqual(prop, "3s")
        process.kill()
        process.wait(timeout=5)
        deadline = time.monotonic() + 10
        while any(pid and Path(f"/proc/{pid}").exists() for pid in pids):
            if time.monotonic() >= deadline:
                self.fail("runtime limit failed to stop orphaned control group")
            time.sleep(.1)
        self.assert_unit_stopped(process, pids)

    def test_termination_during_launcher_start_does_not_leave_unit(self):
        for delay in (.005, .01, .02, .04, .08):
            with self.subTest(delay=delay):
                self.marker.unlink(missing_ok=True)
                self.create_wrapper("stubborn")
                process = subprocess.Popen(["/bin/sh", str(self.wrapper)],
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE)
                self.addCleanup(self.terminate, process)
                time.sleep(delay)
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=12)
                time.sleep(.4)
                pids = json.loads(self.marker.read_text()) if self.marker.exists() else []
                self.assert_unit_stopped(process, pids)


if __name__ == "__main__":
    if sys.argv[1:] == ["--inside-container"]:
        virt = command("/usr/bin/systemd-detect-virt", "--container", capture_output=True)
        if (os.geteuid() != 0 or virt.stdout.strip() not in ("docker", "podman")
                or os.environ.get("PISERV_ISOLATED_SYSTEMD_FIXTURE") != "1"):
            raise SystemExit("This fixture must run as root in an explicitly selected isolated container")
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    else:
        run_isolated()
