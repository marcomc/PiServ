SHELL := /bin/sh
.DEFAULT_GOAL := help
.NOTPARALLEL:

SOURCE := hermes-desktop-system-trust.command

.PHONY: help install remove uninstall status test install-desktop remove-desktop status-desktop install-cli remove-cli status-cli test-connection trust-install trust-status trust-test trust-remove

help:
	@printf '%s\n' \
	  'make install   Install the Desktop launcher and PiServ CLI' \
	  'make status    Verify the Desktop launcher and PiServ CLI' \
	  'make test      Test both tools in a temporary home' \
	  'make remove    Remove the managed launcher and PiServ CLI' \
	  'make install-desktop | status-desktop | remove-desktop' \
	  'make install-cli | status-cli | remove-cli' \
	  'make test-connection  Check SSH and the PiServ Hermes Gateway' \
	  'make trust-install | trust-status | trust-test | trust-remove' \
	  'make uninstall Alias for remove'

install:
	@python3 hermes_desktop.py check-install
	@python3 hermes_cli.py check-install
	@python3 hermes_desktop.py install
	@python3 hermes_cli.py install

install-desktop:
	@python3 hermes_desktop.py install

status: status-desktop status-cli

status-desktop:
	@python3 hermes_desktop.py status

test:
	@sh -n "$(SOURCE)"
	@shellcheck --enable=all "$(SOURCE)"
	@shellcheck --enable=all hermes-piserv
	@python3 -m unittest discover -s tests -p 'test_*.py'

remove:
	@python3 hermes_desktop.py check-remove
	@python3 hermes_cli.py check-remove
	@python3 hermes_cli.py remove
	@python3 hermes_desktop.py remove

remove-desktop:
	@python3 hermes_desktop.py remove

uninstall: remove

install-cli:
	@python3 hermes_cli.py install

status-cli:
	@python3 hermes_cli.py status

remove-cli:
	@python3 hermes_cli.py remove

test-connection:
	@ssh -o BatchMode=yes -o ConnectTimeout=5 -- "$${PISERV_SSH_TARGET:-piserv}" \
	  'systemctl is-active --quiet hermes-gateway.service'
	@echo 'PiServ Hermes Gateway is active.'

trust-install:
	@python3 hermes_trust.py install

trust-status:
	@python3 hermes_trust.py status

trust-test:
	@python3 hermes_trust.py test

trust-remove:
	@python3 hermes_trust.py remove

.PHONY: check-install check-remove
check-install:
	@python3 hermes_desktop.py check-install
	@python3 hermes_cli.py check-install

check-remove:
	@python3 hermes_cli.py check-remove
	@python3 hermes_desktop.py check-remove
