FROM debian:13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       openssh-client openssh-server sudo python3 python3-venv ca-certificates \
    && python3 -m venv /opt/ansible \
    && /opt/ansible/bin/pip install --no-cache-dir 'ansible-core>=2.16,<2.22' \
    && rm -rf /var/lib/apt/lists/*

ENV PATH="/opt/ansible/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ENV HERMES_DESKTOP_SSH_TEST_CONTAINER=1
WORKDIR /workspace
CMD ["python3", "-B", "ansible/roles/hermes_agent/tests/test_desktop_ssh.py"]
