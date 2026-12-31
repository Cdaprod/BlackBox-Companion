[object Object]
## First-ever readiness increment (candidate, 2026-12-31)

The live catalog was inspected read-only. It contained 67,739 registered
assets and 17,188 current videos (664,328.61 seconds total; median 17.99 s,
p95 141.51 s). Of these, 14,824 were portrait, 2,321 landscape and 43
unknown/square. There were 971 historical local observations and 16,185
historical network-required records. These are not current availability
decisions and may overlap. Original byte sizes were not populated in this
catalog; codec distribution and universal storage projections remain unknown.
One asset had retained first-frame evidence; the remaining playback histories
are unknown, not confirmed never played.

One additional real video was nominated through the existing bounded,
network-disabled production pilot. It completed, bringing the durable total
to two manifests / 7,468,387 bytes. The existing ledger showed zero new
source leases after the pilot request. The pilot did not change the deployed
revision or budget. This is not authorization for unrestricted historical
backfill. The two durable assets represent approximately 0.012% of catalog
videos; broader first-ever coverage is not established.

### Candidate behavior

- An authenticated local pilot endpoint nominates previously observed local
  videos through the existing durable worker. The shared three-item pilot
  ceiling, storage reserve, per-item limit, and network-disabled native
  resolution remain enforced. Observations are rechecked by PhotoKit; failed
  attempts are not automatically repeated. Indexed acquisition cannot claim a
  local-only pilot.
- The MCP cache-only path can read an authorized, complete Standard durable
  MP4 directly when it fits both the 20-second window and 8 MiB transport
  bound. Chunk reads recheck authorization and the durable revision. It does
  not encode or acquire a source. Longer or larger assets still require a
  compatible window; no general first-ever readiness claim is made.
- The existing preview cache and normal explicit preparation remain available.
  No new retrieval policy, storage ceiling or public endpoint is introduced.

### Real-media evidence

Run `python tools/playback_real_probe.py --catalog <read-only-catalog>
--durable-root <read-only-store> --samples 5` in a network-disabled isolated
runtime with the catalog and store mounted read-only. The probe prints only
aggregates. Its catalog shim uses the actual candidate MCP adapter, durable
lookup, authorization and chunk reader. The probe forbids encoding. It measures
assembled bytes and FFmpeg decoded frames, not display presentation or a live
ChatGPT host. SQLite WAL access needs a continuously open read connection.

On two authorized durable assets, five trials each: 10/10 decoded; assembly
p50 96.91 ms / p95 123.99 ms; intent through FFmpeg decoded frame p50 181.74 ms /
p95 233.29 ms. This is ten repeated trials across two assets, not a
representative first-ever playback distribution. Process CPU was 2,202.4 ms
(including inventory), child CPU 1,099.0 ms, peak process RSS 138,852 KiB in
the Linux qualification container. No source acquisition was requested by
the probe. The source ledger was checked separately after the bounded pilot.

### Remaining qualification and rollback

Actual ChatGPT and physical iPhone presentation, sustained playback and seek,
native presentation, longer media window preparation, source codec and size
coverage, and a representative first-ever sample remain open. The candidate
is not activated. Existing production PMR and rollback assets remain in place.
To roll back a future approved release, restore the matching previous bridge,
signed agent and widget using the existing release procedure; retain the
durable store and retrieval ledger. The local pilot endpoint can be disabled
by restoring the previous bridge without deleting media.
