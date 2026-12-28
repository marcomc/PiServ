#!/usr/bin/env python3
"""Regression tests for the delegation MCP stdio acceptance harness."""

import pathlib
import runpy
import subprocess
import sys
import unittest

HARNESS = runpy.run_path(
    str(pathlib.Path(__file__).resolve().parents[1] / "test-hermes-delegation-mcp.py")
)


class HarnessTests(unittest.TestCase):
    def test_exercise_with_coalesced_notifications(self):
        server = """
import json, os, sys
for line in sys.stdin.buffer:
    request = json.loads(line)
    if "id" not in request:
        continue
    result = {
        1: {"protocolVersion": "2025-06-18"},
        2: {"tools": [{"name": "delegate_task"}]},
        3: {"content": [{"type": "text", "text": "fixture"}]},
    }[request["id"]]
    frames = [{"method": "notice"}, {"id": request["id"], "result": result}]
    os.write(1, b"".join(json.dumps(frame).encode() + b"\\n" for frame in frames))
"""
        result = HARNESS["exercise"]([sys.executable, "-c", server], "fixture", 2)
        self.assertEqual(result["content"][0]["text"], "fixture")

    def test_notification_and_multiple_responses_in_one_write(self):
        code = (
            "import os, time; "
            'os.write(1, b\'{"method":"notice"}\\n{"id":1}\\n{"id":2}\\n\'); '
            "time.sleep(10)"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code], stdout=subprocess.PIPE
        ) as process:
            try:
                reader = HARNESS["ResponseReader"](process)
                self.assertEqual(reader.read_response(1, 2), {"id": 1})
                self.assertEqual(reader.read_response(2, 2), {"id": 2})
            finally:
                process.terminate()

    def test_fragmented_utf8_frame(self):
        code = (
            "import os, time; "
            'os.write(1, b\'{"id":1,"value":"\\xc3\'); '
            "time.sleep(.05); os.write(1, b'\\xa8\"}\\n'); "
            "time.sleep(10)"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code], stdout=subprocess.PIPE
        ) as process:
            try:
                reader = HARNESS["ResponseReader"](process)
                self.assertEqual(reader.read_response(1, 2), {"id": 1, "value": "è"})
            finally:
                process.terminate()

    def test_partial_frame_times_out(self):
        code = "import os, time; os.write(1, b'{\"id\":'); time.sleep(10)"
        with subprocess.Popen(
            [sys.executable, "-c", code], stdout=subprocess.PIPE
        ) as process:
            try:
                reader = HARNESS["ResponseReader"](process)
                with self.assertRaisesRegex(HARNESS["ProtocolError"], "timed out"):
                    reader.read_response(1, 0.2)
            finally:
                process.terminate()


if __name__ == "__main__":
    unittest.main()
