# Reproducible, disposable composition rendering

## Storage contract

**Persistent:** the saved composition revision, source asset IDs and exact revisions,
source intervals, timeline/order, track and caption decisions, output format,
render job receipts, source content digests, and review metadata. The
persistent metadata is not a rendered video and never grants source access.

**Temporary:** PhotoKit render-source transfer buffers and encoded review/upload
derivatives. For commissioned production both directories are private, owned
by the bridge's non-root account, and located on Docker's existing
`/dev/shm` **tmpfs**:

- `/dev/shm/companion-render-sources` — received current PhotoKit representations.
- `/dev/shm/companion-render-outputs` — FFmpeg work files, validated MP4,
  captions and a transient manifest.

Neither directory is a bind mount or a named Docker volume. The bridge checks
this at startup and fails closed if an environment override redirects either
root to durable storage, if the mount is not tmpfs, or if a directory is not private.
Do not substitute `/var/lib/blackbox`, the upload spool, or a served web directory.

PhotoKit's native `ManagedAcquisition` may still create an OS-managed **temporary**
local representation during acquisition. Its deletion is receipt-gated. This
design eliminates durable *composition outputs* and bridge source buffers; it
does not claim an end-to-end zero-copy encode or guarantee that no temporary
bytes ever touch the Mac's local SSD.

## Review, release and recreation

1. Select an exact saved composition revision and review the source intervals.
2. Explicitly authorize the current PhotoKit source-transfer grant and then
   confirm a separate render execution. No grant is inferred from the recipe.
3. The existing `RenderExecutor` renders with FFmpeg, decodes/validates output,
   stores a bounded job receipt, and exposes authenticated review/download
   endpoints. A temporary derivative is **not** registered as a durable
   `media_assets` record or a published deliverable.
4. Preview in the browser or transfer the temporary MP4 to a platform uploader
   using the authenticated file endpoint. Uploading/publishing, destination
   permissions and rights approval remain separate; this increment does not
   create an automatic platform upload integration.
5. Select **Discard temporary video** or call authenticated
   `POST /api/media/renders/{job_id}/release`. This removes the source-independent
   review derivative but retains its saved composition and history.
6. Rerender the saved plan only after checking that every original is still
   available at its exact revision and obtaining a **new** execution/transfer
   authorization. An original that is deleted, cloud-unavailable, revised or
   unlicensed cannot be recreated merely from its old recipe.

Review files expire after **30 minutes without access**; a validated file
request refreshes its bounded timer. Bridge restart discards any surviving
temporary source/output directories. Expired history stays visible without a
playback URL; it can be rerendered through normal admission.

## Resource and release safeguards

The current Docker shared-memory mount is 512 MiB total; it is **shared** by
source transfers and rendered outputs. The observed source acquisition policy
also limits concurrency, source duration and bytes. The pipeline must reject
oversized/overcommitted work rather than silently fall back to persistent disk.
Large or complex productions may require segmented streaming or an explicitly
approved larger memory budget; neither is silently enabled here.

`agents/perception/commission_poster_studio.py` retains its verified
predecessor image, policy, render quiescence, vector retention and rollback
checks. Its opt-in `--apply --enable-render-roots` path creates the two
tmpfs directories as the existing unprivileged bridge user and allows exactly
those two environment additions; all other Compose settings and mounts must
remain unchanged. `--check` is read-only.

Do not equate a passing unit test or a built bridge image with verified native
Photos rendering. End-to-end acceptance requires an operator-authorized
current-revision Photos source, video **and** audio verification, successful
review playback, cleanup evidence and independently checked rollback.

## Fragmented streaming review

`POST /api/media/compositions/{revision}/stream-review` consumes the same exact
saved plan and separate execution grant, emitting fragmented H.264/AAC MP4.
The browser uses MediaSource, 64 KiB appends and bounded forward/back buffers;
it does not accumulate the entire output as a Blob. Closing the review aborts
the HTTP reader and propagates cancellation into acquisition and encoding.
Unsupported browsers retain the separately authorized temporary-render option.

The producer records `completion_scope=encoder_output`; `transport_state`
distinguishes a sent HTTP response from an interrupted transfer.
`delivery_verified=false` remains explicit because server writes do not prove
client receipt or successful playback. Streaming retains no output binary.

The existing acquisition buffer ledger reserves outstanding tmpfs bytes and
accounts for native staging separately from the bridge copy during transfer.
Staged output reserves at most 256 MiB (or one quarter of the configured
processing budget), plus 4 MiB for metadata, and keeps 64 MiB filesystem
headroom. Final size checks supplement FFmpeg's approximate output limit.
Expired/released artifacts release reservations only after file cleanup.
PhotoKit private caches and FFmpeg resident memory are not measured by this
storage ledger; actual host pressure remains governed separately.
