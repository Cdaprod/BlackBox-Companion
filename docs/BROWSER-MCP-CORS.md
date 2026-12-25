# Browser MCP maintenance

The query client preserves the design from `fix/browser-mcp-client` at `5dcea17`.
It uses `/mcp/` (the slash avoids the mount redirect), the revision-bound binary
poster endpoint, and the existing bounded PhotoKit browser preview for Photos
videos. The client never approves network retrieval. Non-Photos streams require
an operator session; bearer-authenticated temporary previews are bounded to 24 MiB
in memory and released when closed. Serve the client from the Companion HTTPS
origin; credentials remain in memory only.

The existing CORS middleware permits and exposes MCP protocol headers. At an
approved cutover, configure `MCP_ALLOWED_ORIGINS` with the exact trusted client
origin alongside `CORS_ORIGINS`, and retain the ingress host in
`MCP_ALLOWED_HOSTS`. Do not use wildcard or null origins for this client. MCP
continues to require its service bearer; CORS does not grant access. Preserve
existing configuration and image for rollback.

Live Chrome qualification against the running deployment: authenticated search
returned 50 observations, a poster decoded, and an inline video reached ready
state 4 without page errors. Live MCP initialization returned 403 because
`MCP_ALLOWED_ORIGINS` was unset. In an isolated container with the exact origin
configured, MCP initialization, tool discovery and authenticated search passed;
untrusted origins and invalid credentials were rejected. Production remains
unchanged pending cutover approval.

Earlier Handoff receipts: `4ffd8084ecb18338858bc495bd26e66a` (preflight),
`31976ddf76d2b37b8b6d7aa26a6eb6a4` (middleware),
`d5c73bb5a6e07c30908bc0d8a6c909c9` (focused check).
