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
