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

## Commissioning receipt (2026-12-31)

The matching bridge, dashboard and signed Photos agent are active at
`8009954c4b684ae8d7a2afa3c9e982d66be4f096`. The previous verified release was
`3690873d0301f976176f1c3318e78804f24700fc`. The initial `9b67498` cutover
was rolled back when the image lacked the contract JSON. The successor
packages that directory and checks image contents before switching. The
previous signed app, image tags and Compose configuration remain available
in the private rollback receipt. No budgets or storage policies changed.

Image identities:

- Bridge: `sha256:9ba867c3157077be24c633f33d27c869ab3184aa6ca932139b6ddc71e7cc7564`
- Dashboard: `sha256:3774d3aebae080240f24d04c46eff703be76742516b85bea33cc0a4f73ae27b3`

One authorized, previously durable real proxy was probed after activation:

| Stage | Loopback | Caddy HTTPS |
| --- | ---: | ---: |
| Open | 43.7 ms | 43.0 ms |
| First response byte | 11.5 ms | 14.9 ms |
| Full response, 4,505,337 bytes | 46.6 ms | 57.3 ms |
| Start range, 1,024 bytes | 17.1 ms | 16.9 ms |
| End range, 1,024 bytes | 10.1 ms | 15.6 ms |

Both paths returned matching range bytes, valid 416 responses, correlated
headers and anonymous rejection. The cutover probe added zero source leases.
A separate full MCP transport check assembled 839,065 bytes in five chunks,
decoded a frame and added zero source leases; ready time was 59.8 ms.
A full HTTP decode check also passed. A Chromium component check over
verified HTTPS presented its first frame in 268 ms, sought in 41.1 ms and
presented replay in 65 ms, with no additional preview open. This used an
authorized service identity and the shipped media card; it did not exercise
an interactive operator sign-in. These are single local observations, not
percentile, remote tunnel or iPhone results.

The previous 65.22-second observation has no correlated trace and cannot be
attributed retroactively. Capture a fresh client trace before claiming its
cause. The remaining device gate is to open a durable video in the signed-in
iPhone workspace and ChatGPT widget, seek and replay, then compare the client
QoE trace and source ledger. Actual external tunnel connectivity, native UI
presentation, interrupted transfers and cold cloud acquisition remain
unqualified in this increment.
