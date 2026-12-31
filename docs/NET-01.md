# NET-01: distributed media delivery

## Boundaries and topology

The current Compose configuration and a live authenticated probe were inspected
on 2026-12-31. This describes the observed installation, not a recommendation
to expose additional ports.

| Component | Boundary | Ownership and authentication |
| --- | --- | --- |
| Signed macOS Photos agent | HTTPS/HTTP client to the bridge; PhotoKit on the host | Agent credentials and Photos authorization; local staging is host-owned |
| Python bridge | Host loopback 127.0.0.1:8795 to container port 8795 | Service bearer or operator session, with separate agent and MCP permissions |
| Companion web | Caddy HTTPS on host port 8443, proxying /api and /auth to the bridge | Existing operator session or bearer; internal CA must be trusted by the client |
| Caddy | Container to bridge and dashboard on the private Compose network | TLS termination, origin policy for /browser; host port currently published on all interfaces |
| ChatGPT tunnel | Container to bridge /mcp-read/ on the private Compose network | Dedicated read authorization; external tunnel handled by the existing tunnel service |
| Durable store | Host directory bind-mounted into bridge | Private owner-managed storage; host and Docker paths differ on Docker Desktop |
| Native playback | Agent-scoped bridge endpoints and AVFoundation | Agent authorization and current source revision; no raw host path sent to remote clients |

The bridge's loopback port and Caddy's published port are different trust
boundaries. The existing Caddy publication is not a reason to expose PhotoKit or
the bridge directly. The actual external tunnel and iPhone network path need
separate client evidence. The Caddy root certificate is available through the
existing authenticated installation procedure; never disable TLS verification.

## Playback sequence

1. The client selects an asset and revision. The bridge authorizes the request.
2. The resolver looks for an authorized, current durable representation, then
   a compatible hot representation. Only an eligible miss can request a
   separately authorized source acquisition.
3. Web clients request the session's relative video URL through Caddy or the
   bridge. GET and HEAD use the same authorization; GET ranges support 206 and
   unsatisfiable ranges return 416 with Content-Range: bytes */length.
4. MCP uses its guarded chunk transport, not a client-visible filesystem path.
   Native playback uses the agent-scoped path. Both retain their existing
   authorization rules.
5. The client decodes, seeks and replays. A server response is not evidence of
   a presented frame; client QoE telemetry remains necessary.

## Correlation and limits

Preview HTTP responses carry a unique X-Request-ID, a validated
X-BlackBox-Trace-ID (the QoE session ID when supplied), and Server-Timing
app duration up to response headers. This duration does not measure Caddy,
network transfer, decoding, or first presentation. Browser and server clocks
are not subtracted. The durable lookup is marked as a cache hit in QoE.
Other API and MCP calls do not acquire these preview-specific headers.

## Repeatable authenticated probe

Run from an authorized machine with a trusted CA and a bearer supplied in
the BLACKBOX_BRIDGE_TOKEN environment variable. Supply a current asset_id and
revision as JSON on stdin from a private local source; do not commit bindings
or tokens. For example:

    python3 tools/net01_probe.py --base-url https://HOST:8443 --ca-file CA.pem < PRIVATE_INPUT.json

The probe requests cache-only playback and requires a full durable proxy. It
checks anonymous rejection, HEAD, full delivery, matching start/end ranges,
and 416, then closes its session. It reports client timings, byte counts and
correlation without printing asset IDs or credentials. It does not request
a new original or iCloud download. Run separately against the loopback origin
and Caddy to compare paths; HTTP loopback is only permitted on this machine.

## Evidence and remaining qualification

The live read-only baseline returned identical full bytes through loopback
and Caddy, valid 206 ranges, 401 for anonymous access and 400 for a foreign
CORS preflight. The 416 response lacked the bytes unit and preview responses
had no correlation headers. The patch corrects those behaviors and records
durable cache hits. One local sample is not a latency distribution.

The automated contract tests cover the corrected response. Physical iPhone
playback, real remote tunnel playback, interrupted transfers, and a signed-in
workspace journey remain separate gates. A successful probe does not prove
decoder presentation. No retrieval limits or network bindings are changed.

## Rollback

Use the existing guarded release procedure to restore the preceding bridge
and matching signed agent if a deployed release fails health or playback
checks. Preserve the durable directory and retrieval ledger. The probe and
response-header changes do not migrate stored media.
