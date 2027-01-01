SHELL := /bin/sh
.DEFAULT_GOAL := help
.NOTPARALLEL:

.PHONY: help install status test remove install-client status-client test-client remove-client install-routes status-routes test-routes remove-routes trust-install trust-status trust-test trust-remove

help:
	@printf '%s\n' \
	  'make install   Install the macOS clients and routing service' \
	  'make status    Inspect both components' \
	  'make test      Run their offline tests' \
	  'make remove    Remove the routing service and macOS clients' \
	  'make {install,status,test,remove}-client  Manage client tools only' \
	  'make {install,status,test,remove}-routes  Manage routing only' \
	  'make trust-{install,status,test,remove}  Manage certificate trust explicitly' \
	  'See tools/README.md for configuration and certificate trust.'

install:
	@$(MAKE) test
	@$(MAKE) -C macos check-install
	@$(MAKE) -C macos-routes check-install
	@$(MAKE) -C macos install
	@$(MAKE) -C macos-routes install

status: status-client status-routes
test: test-client test-routes

remove:
	@$(MAKE) -C macos check-remove
	@$(MAKE) -C macos-routes check-remove
	@$(MAKE) -C macos-routes remove
	@$(MAKE) -C macos remove

install-client status-client test-client remove-client:
	@$(MAKE) -C macos $(patsubst %-client,%,$@)

install-routes status-routes test-routes remove-routes:
	@$(MAKE) -C macos-routes $(patsubst %-routes,%,$@)

trust-install trust-status trust-test trust-remove:
	@$(MAKE) -C macos $@
