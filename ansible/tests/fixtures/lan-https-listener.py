"""Hold a wildcard TCP HTTPS socket for an isolated Linux test."""

import socket
import sys

with socket.socket() as listener:
    listener.bind(("0.0.0.0", 443))
    listener.listen()
    print("ready", flush=True)
    sys.stdin.read()
