# 0021: Delegate through the existing Hermes Gateway

## Decision

Keep the restricted SSH principal and MCP `delegate_task` interface. Connect
only to an explicitly discovered Gateway endpoint using the native client.
Use the normal Hermes identity, workspace and effective policy.

## Consequences

Each approved key grants the ability to request actions with the main
Gateway's permissions, including its enabled network and Home Assistant
tools. The SSH principal remains limited to the fixed command. The Gateway
owns tool execution. An unavailable owner rejects new work. Cancellation
requests an interrupt and the adapter never retries an ambiguous submission.

The [operator procedure](../runbooks/hermes-delegation-mcp-ssh.md) covers
the previous broker grant, key revocation, session verification and recovery.
The new deployment requires neither a second profile nor a credential broker.
