"""Compare the SNI-selected server certificate with a managed PEM certificate."""

import hashlib
import hmac
import socket
import ssl
import sys
from pathlib import Path


def matches(address, port, hostname, certificate):
    expected = ssl.PEM_cert_to_DER_cert(Path(certificate).read_text(encoding="ascii"))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((address, int(port)), timeout=5) as connection:
            with context.wrap_socket(connection, server_hostname=hostname) as tls:
                actual = tls.getpeercert(binary_form=True)
    except OSError:
        return False
    return hmac.compare_digest(
        hashlib.sha256(actual).digest(), hashlib.sha256(expected).digest()
    )


if __name__ == "__main__":
    sys.exit(0 if matches(*sys.argv[1:]) else 1)
