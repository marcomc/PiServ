"""Supply the import contract only to an unprivileged fixture runtime."""

import os


if os.geteuid() == 0:
    raise PermissionError("Gateway modules must load as the service user")

discover_gateway_endpoint = connect_gateway = object
GatewayChatView = MCPServer = object
ToolError = Exception
