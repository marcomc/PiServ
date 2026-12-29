"""Start a local TCP listener with the Caddy process name for Linux tests."""

import ctypes
import socket
import sys

if ctypes.CDLL(None).prctl(15, b"caddy", 0, 0, 0) != 0:
    raise SystemExit("Cannot set fixture process name")
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    print(listener.getsockname()[1], flush=True)
    sys.stdin.read()
