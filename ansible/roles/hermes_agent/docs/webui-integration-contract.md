# WebUI Integration Contract

The Agent's writable home contains models, providers, fallback settings,
plugins, MCP connectors, memory preferences and CLI toolset selection. The
root-controlled managed scope contains Agent dashboard authentication and
security restrictions. WebUI has a separate password and environment file.

A WebUI implementation must preserve the writable configuration and keep
managed security settings effective for every session. It must not recreate
or force-enable a deleted or disabled connector. When an integration needs an
environment file, an absent optional file must not block an unrelated session.

Before replacing the current adapter, test the pinned upstream writers against
all of the following cases.

- An MCP header with a `${VARIABLE}` reference stays a reference after a
  different connector is added, edited, disabled or deleted.
- Concurrent edits either preserve both changes or return a conflict without
  overwriting either writer's data.
- Invalid or unreadable YAML is never replaced with an empty configuration by
  profile or ordinary settings writers.
- Profile-specific reads and writes preserve unrelated settings and do not
  expose another profile's credentials.
- A session toolset override cannot enable a denied toolset or bypass managed
  approval settings. Check the effective tool catalog and an attempted action.
- Desktop/backend, WebUI and Gateway discover the same enabled manually added
  connector. Check each intended client and an explicit MCP-disabled case.
- WebUI authentication and existing sessions behave as intended after the
  service change. Agent dashboard credentials are not WebUI credentials.
- Back up and restore WebUI's root-owned password and environment as separate,
  explicit external credential files. Verify their bytes and metadata together.

The pinned upstream config expands environment references before saving the
full configuration. A local fixture showed that a synthetic reference became a
literal value after the unmodified save path. A smaller upstream fix may
replace the adapter only after the preservation and security checks pass.
