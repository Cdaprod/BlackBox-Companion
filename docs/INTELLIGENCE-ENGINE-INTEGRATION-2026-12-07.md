# Intelligence Engine integration — 2026-12-07

## Verified implementation
- Durable discovery plans in the existing SQLite database; content-addressed, revision-bound source and selection identities, immutable relationship evidence snapshots. No duplicate media registry or vector space. Current evidence is revalidated using the existing production relationship validator, including after relationship cache rotation. Invalid or revoked sources fail closed; historical rows are retained.
- Existing progressive worker reconciles plans no more than once per minute. Owner-only GET, explicit reconcile and draft routes. Draft creates a reviewable two-source composition with existing production contracts; no render or publication permission follows.
- Discoveries UI includes saved narrative cards reusing the shared immersive source cards. Reviewable sequence creation is explicit. Sequence order is deterministic, not verified chronology or causality.
- Current sampled contextual metadata projection distinguishes contained interval evidence from overlapping asset context; retains evidence ID and source revision, never approves keywords, never rewrites historical draft bytes. Speech captions use only aligned words inside a trim; legacy partially overlapped segments without word alignment are omitted.
- Corrected a real external Media Library JavaScript dependency scope defect exposed by the full browser regression. Separate library remains available; default Assets continues to avoid catalog fetch.
- Added real Runtime/SQLite/HTTP integration tests, durable-plan regressions, trimmed transcript test and browser interaction fixture. Existing viewport-prioritized thumbnail broker test corrected to assert actual claimed identity; no change to broker behavior.

## Verification
298 Python tests, 172 subtests, ten JavaScript suites, both inline scripts and external library grid syntax checks passed. Isolated Chromium tests passed at 320, 390, 768, 1440 px, including discovery draft/reconcile, topic filtering, no initial catalog call and no page exceptions or horizontal overflow. Synthetic render/registration/lineage tests included in full suite; no actual personal originals read.
Offline candidate image 3ad80fa1563fdbae9cf71ddc219283eb1e889358b93a105d17af89687bbd9c4a built from the previous verified local runtime. Initial Compose invocation failed because Docker plugin discovery was unavailable in the isolated command environment; prior image remained healthy and original indexing policy restored. Standalone approved Compose executable then performed guarded cutover after active analysis drained. Actual bridge health verified; live unauthenticated discovery route returns 401. Caddy serves exact dashboard SHA256 09b46b36983146672b4bfb489abd88f5387cc2fa472bc8c287ba78c803e7a4a4. Before/after catalog 65,916/65,916; retrieval records 85,800/85,801; existing compositions 2/2; existing production opportunities 1/1. Original indexing policy restored. Named volumes and other services unchanged. Runtime candidate/rollback overrides: .runtime/durable-discoveries-20261207/. No credential changes.

## Remaining commissioning boundaries
The initial persisted plans are thematic two-source rough cuts, not an autonomous long-form story generator. No semantic claim of chronology, narration accuracy, commercial suitability or continuous-shot integrity. Existing original-quality, audio-analysis, render execution and publication gates remain closed without exact source grants and commissioned resolver. Actual signed-in visual review is not available from the current mobile chat browser context; isolated visual and interaction tests are not actual-library evidence. Complete both real-media release demonstrations only under their separate authorization. Prior native-agent/perception installation work remains separate from this verified bridge/dashboard release.

## Live scheduler follow-up

Read-only aggregate verification after policy restoration found five durable discovery plans, 10,205 vector-bearing retrieval records, 65,916 media assets and active progressive analysis. This confirms normal automatic discovery persistence on the deployed instance, not review of individual footage.

## Source publication boundary

The scoped commit was refused by Handoff with its sensitive/binary/oversized-file guard; the dashboard and status document exceed 100 KB. No guard was bypassed and no incomplete commit was pushed. The deployed source remains in the active checkout; HEAD and origin/main were both 03f06ccd7696d006f10c78a241438c0b44bcbe01 before the rejected commit. The original local checksum manifest was preserved in the ignored runtime cutover directory and reconciled with the current local working tree.
