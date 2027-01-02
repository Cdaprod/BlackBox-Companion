# PMR-01: durable browsing representations

The optional host-backed store is independent of the 64 MiB / 24-hour hot
cache. It stores only full-duration H.264 browsing derivatives, keyed by asset,
revision, profile and encoder version. Originals remain under Photos control.
The existing retrieval policies, permissions and hot cache are unchanged.

## Limits and operation

- Maximum durable usage: 20 GiB, with a 5 GiB host free-space reserve.
  This is a logical ceiling, not a preallocation. The host bind mount makes
  free-space checks apply to the host filesystem. Materialization pauses when
  capacity is insufficient. Nothing is evicted automatically.
- Each pilot output is limited to 256 MiB. Native export and bridge staging
  reserve up to 512 MiB on the existing shared processing ledger. The reserve
  is released only after the native agent confirms temporary-file cleanup.
- At most three explicitly nominated historical assets may be piloted. After
  a successful pilot, normal indexing may materialize newly discovered assets
  after the commissioning catalog watermark. Existing assets are excluded from
  automatic materialization; no historical sweep is started. The agent probes
  with network access disabled. An already authorized, active indexing
  acquisition may also supply a nominated asset; its grant is rechecked.
  No new cloud grant or historical sweep is created.
- A complete MP4 is checked for codec, dimensions, duration, fast-start layout
  and a decodable frame. Publication is atomic and checksummed. Incomplete
  uploads are removed on recovery; interrupted native staging remains charged
  until the agent acknowledges cleanup. Failed pilots can be explicitly
  nominated again after cleanup.
- The web player can stream the full durable MP4 using authenticated ranges.
  Native and MCP previews derive bounded representations from the same durable
  file without acquiring the original. Each access rechecks current revision
  and surface authorization. The owner can explicitly delete a derivative.

## Operator controls

Enable `bridge/compose.pmr.yaml` only with `BLACKBOX_PMR_HOST_DIR` set to a
private, owned directory on the host. The overlay refuses to create the path.
Check `GET /api/media/durable/capacity` and
`GET /api/media/durable/pilot` using the authenticated owner interface.
Nominate one current Photos video with
`POST /api/media/durable/pilot` and JSON `{"asset_id":"…","revision":"…"}`.
`DELETE /api/media/durable/{asset_id}?revision=…` explicitly removes that
revision's derivative. Do not expose these operator routes to public clients.

Rollback the service and signed agent to the preceding verified release, remove
the PMR compose overlay, and retain the host directory. Rollback does not delete
durable files or change the retrieval ledger. Restore only after checking the
prior image and signed app identities. No backfill is enabled by deployment.

## Qualification

The automated fixture exercises real MP4 encoding/decoding, byte ranges,
restart, revision checks, authorization, capacity, corruption, cleanup and
cross-surface derivation without new acquisition. Real Photos and physical iOS
playback require separate evidence. A pilot that cannot find a local source
must remain blocked; do not grant cloud access or reset the ledger implicitly.


## Live qualification receipt (2026-12-31)

Release `3690873` was activated with the matching signed Photos agent,
bridge and dashboard. The first cutover was rolled back when the mount guard
encountered Docker Desktop's `/host_mnt` path; the retry verified the exact
host bind and passed authenticated health checks. The prior runtime and
signed agent remain available in the private deployment rollback receipt.

One previously observed local Photos video was nominated through the bounded
pilot. It produced a 4,505,337-byte full-duration derivative (12.902 seconds).
The bridge and signed agent were restarted. With the agent stopped and only the
pilot's temporary Standard derivative removed, the shipped browser media
component presented a frame in 339.6 ms, sought in 40.0 ms and presented replay
in 81.5 ms. Replay opened no additional preview session. These are single
Chromium component observations, not a signed-in workspace or iOS measurement.

Authenticated HTTP returned valid 206 ranges and the full proxy decoded.
The registered MCP read tool returned a proxy chunk while the agent was
stopped. The pilot's original-source lease count remained 1 before and after.
An anonymous media request was rejected. No cloud acquisition was requested.
The agent was relaunched and its heartbeat verified; maintenance was cleared.

The host allocation remains subject to the 5 GiB reserve; 20 GiB is a ceiling,
not a reservation. No historical sweep was started. Full signed-in workspace
interaction, actual ChatGPT iOS playback, cloud acquisition and broader
capacity qualification remain unverified. The browser component test used an
authorized service identity and did not bypass operator sign-in.
