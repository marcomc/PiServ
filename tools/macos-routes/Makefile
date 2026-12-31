SHELL := /bin/sh
.DEFAULT_GOAL := help
.NOTPARALLEL:

ROUTES_CONFIG ?= /Library/Preferences/com.marcomc.home-local-routes.json
PYTHON := /usr/bin/python3

.PHONY: help test plan install status remove check-install check-remove
help:
	@printf '%s\n' \
	  'make test     Run offline tests' \
	  'make plan     Verify current paths without changes' \
	  'make install  Install or update with administrator approval' \
	  'make status   Inspect the managed service' \
	  'make remove   Remove the managed service'

test:
	@$(PYTHON) -B -c 'from pathlib import Path; compile(Path("macos-local-routes.py").read_bytes(), "macos-local-routes.py", "exec"); compile(Path("route_lifecycle.py").read_bytes(), "route_lifecycle.py", "exec")'
	@/usr/bin/plutil -lint com.marcomc.home-local-routes.plist
	@$(PYTHON) -B -m unittest discover -s tests -p 'test_*.py' -v

plan:
	@$(PYTHON) -B macos-local-routes.py --config "$(ROUTES_CONFIG)" --plan

check-install:
	@sudo $(PYTHON) -B route_lifecycle.py check-install --config "$(ROUTES_CONFIG)"

check-remove:
	@sudo $(PYTHON) -B route_lifecycle.py check-remove

install: test
	@sudo $(PYTHON) -B route_lifecycle.py install --config "$(ROUTES_CONFIG)"

remove:
	@sudo $(PYTHON) -B route_lifecycle.py remove

status:
	@sudo $(PYTHON) -B route_lifecycle.py status
