# Changelog

All notable changes to this role are documented here.

## [Unreleased]

- Bootstrap optional native catalog plugins as the service user and preserve
  manual changes, including removals and disabled plugins.
- Separate privileged core installation from user package management. Start
  consumers with the selected service dependencies and validate live leases.
- Save native package selection and locked workspace inputs for verified
  recovery while excluding regenerated environments.
- Support project-selected Python extras in the service-owned Hermes PM
  environment without changing the configured speech provider.
- Defer dependent probes during a pending runtime or service PM bootstrap and
  validate service PM paths before replacing the runtime.

- Use Hermes-managed uvx for user-owned MCP packages and exclude
  standard uv caches from backups.

- Use the native managed scope for required security and dashboard policy while
  preserving user-managed models, connectors, plugins and configuration.
- Seed Home Assistant once with a durable marker and provide explicit reseeding.
- Back up explicitly registered private external credential files and retain
  user-owned plugin and skill dependencies.
- Guard service startup against missing or ineffective managed policy, and
  include the managed overlay and guard in scheduled backups.

- Derive the Gateway's UniFi credential mask from the installed Agent policy.
  Reconcile stale mounts and verify access under the running service identity.
- Share Gateway unit ownership checks with dependent playbooks and allow
  runtime refreshes to use the normal verified restart path.
- Batch path resolution and inode checks during Codex preflight. Keep the
  active link and its versioned executable as the only allowed output pair
  with the same canonical path.
- Stage private installer records in a sandboxed oneshot for unprivileged,
  verified backups. Preserve source metadata and retain prior archives on failure.
- Add isolated restore and SQLite snapshot validation for scheduled archives.

- Authenticate checkout metadata before invoking Git. Verify the origin,
  index and tracked content through the same read-only check for the Agent,
  Gateway and dependent services.
- Verify the installed revision and dependency fingerprint before starting
  dependent services. Withdraw the runtime record during installation and
  reject stale or unverified package environments.
- Recover missed service restarts after a runtime upgrade, even when the
  selected interpreter path does not change.
- Add the optional `gateway.yml` entry point to run scheduled jobs with the
  installed Agent interpreter and validated configuration.
- Reconcile writable state directories and empty installation locks without
  recursively changing the private home or existing backups.

- Pass the runtime home variables to the messaging MCP discovery subprocess.

- Scope Git safe-directory trust to the runtime version probe for the
  configured Hermes checkout.

- Exclude nested dependencies and build output from terminal UI fingerprints,
  and verify the synchronized runtime before recording its digest.

- Accept an unlisted `a2a` only when the installed resolver proves the
  explicit deny rule overrides an opt-in.

- Detach selected PM files linked to the root-controlled uv wheel cache before
  reconciling ownership. Reject unrecognized shared files.

- GitHub CI for this role is intentionally disabled in this repository while
  Hermes Agent remains integrated inside PiServ. Local validation remains via
  the project playbooks; full role-level Molecule + lint CI is deferred to the
  future standalone role repository.

- Added a deployment-agnostic `essential` Molecule scenario as the nested-role
  CI gate, while retaining the exhaustive `default` lifecycle and hardening
  matrix for explicit runs and future standalone Galaxy release validation.
- Reject foreign configured systemd unit targets and unsafe or foreign download
  caches during early preflight, before package or runtime mutation.
- Reject colliding service names and require a private role marker before
  reusing an existing canonical download cache.

- Run dashboard asset builds as the Hermes runtime identity, validate custom
  Codex state roots, converge dashboard username changes without rotating
  secrets, and reconcile obsolete managed local-model units.
- Restore dashboard build ownership after failures and identify removable
  local-model units through a fail-closed root-owned checksum manifest that is
  reconciled even when local models are disabled.

- Prepared the initial `0.1.0` release candidate for standalone Ansible Galaxy
  publication after validated project use.
- Added Galaxy metadata, complete argument specifications, fixture-based
  Molecule coverage, a release runbook, and an extraction-ready CI workflow.
- Kept the role Debian ARM64, loopback-only, Codex-backed, and restricted to
  the memory and skills toolsets by default.
- Rebuild the managed dashboard terminal UI when its recorded Hermes revision
  differs from the pinned source revision, with Molecule coverage for the
  bundle and revision marker.
- Kept deployment-specific provenance plugin names and model-route
  classifications in the consuming playbook rather than role defaults.
- Made the response provenance label deployment-configurable while retaining a
  generic role default.
- Kept local-model installation inert by default, gated enabled deployments on
  an active cgroup v2 memory controller, and validated bounded memory settings.

[Unreleased]: https://github.com/marcomc/ansible-hermes-agent/compare/0.1.0...HEAD
