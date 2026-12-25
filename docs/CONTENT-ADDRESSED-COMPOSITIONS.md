# Content-addressed compositions and non-destructive editorial workspaces

## Authority and scope

This describes the existing implementation, not a new storage engine. Source:
`bridge/production.py` (digest, Composition, compose, composition and API routes),
`bridge/render_plan.py`, `bridge/derivative_lineage.py` and
`bridge/deliverable_contract.py`. See #60 for architecture qualification and #56
for the Projects workspace. EDIT-03 and destination authorization remain separate.

A source asset and its revision identify media. A saved virtual selection names a
source interval. A composition is an editorial manifest referencing selections;
a revision is an immutable-by-application snapshot in a parent chain. A mutable
composition row points to its current revision. A rendered derivative is a
separate, explicitly authorized artifact with its own lineage.

```mermaid
flowchart LR
  P[Composition ID] -->|current_revision| R[Revision]
  R -->|parent_id| H[Earlier revision]
  R --> M[Manifest and content hash]
  M --> S[Exact source revisions and intervals]
  M -. explicit render authorization .-> D[Derivative and validation]
```

## Identity and persistence

`digest` computes SHA-256 of UTF-8 Python JSON with sorted keys, compact
separators and NaN disallowed. It uses Python's default JSON escaping and number
serialization; this is not a claim of RFC 8785 conformance. Manifest
`schema_version` is 1; timeline times use integer microseconds at rate 1,000,000.
The content hash covers the complete content object: ordered timeline, output,
audio, captions, caption state, destination and relationship evidence. Each
timeline entry references its source revision, selection and recipe revision,
source interval, composition offset and duration. Optional trim-origin fields
retain the original selection reference.

For a new composition, the ID is the digest of the name and ordered initial
selection IDs. An update supplies the composition ID and expected current
revision. The revision ID hashes the composition ID, parent, name, content and
content hash. Equal content hashes do not imply equal revision IDs or physical
deduplication. Source identity does not prove source bytes or current availability.

SQLite stores `compositions(id,current_revision)` and
`composition_revisions(id,composition_id,parent_id,payload)`. The save path
validates selections, source revisions, bounds and caption timing, then uses
`BEGIN IMMEDIATE` and rechecks the expected head and source revisions before
inserting the revision and updating the head in the transaction. A stale head
returns HTTP 409. This is application-level protection; the schema does not
establish an immutable-row trigger or a general content-addressed object store.
Read-time recomputation of every digest, backup/retention guarantees, physical
manifest deduplication, idempotency keys and concurrent stress qualification
remain separate verification work.

## Authenticated contracts and lifecycle

| Operation | Existing behavior |
| --- | --- |
| List | `GET /api/media/compositions` returns up to 50 current heads; not full history. |
| Recall | `GET /api/media/compositions/{revision}` returns the exact revision, parent, content and source-stale indication. |
| Save | `POST /api/media/compositions` with ordered selection IDs, optional source trims, settings and, for updates, composition ID plus expected revision. Saving does not authorize rendering or acquire originals. |
| Branch | Omit ID and expected revision and choose a different name. New identity is deterministic from name and initial selections; identical requests may return the existing composition or conflict. This is not an arbitrary UUID-based clone. |
| Restore | Hydrate the exact revision and validate its source selections. Opening does not move the head. Updating an older revision conflicts if the head has advanced. To retain independent changes, save as a new named production. |
| Preview | Resolve authorized representations through existing playback contracts; unavailable or stale sources remain unavailable. |
| Render / export / publish | Separate readiness, execution, artifact validation and destination permissions. A saved manifest is not a rendered deliverable. |

Revision history in Projects follows parent links on demand, bounded to 20 per
view. There is no revision enumeration endpoint or head rewind in this UI.
Historical hydration requires current source and selection availability.
Working editor state is retained independently per open revision in the browser
session; navigation does not save or mutate a composition. This is not durable
autosave across reloads. Save explicitly before closing the session. Opening a
revision restores its saved sequence; parked workspaces retain local edits,
selection and playhead. The editor uses the same authoritative CAS references
without copying media.

## Workspace responsibilities

Home resumes; Assets discovers and previews; Library curates references;
Projects edits and selects revisions; Portfolio tracks commercial lifecycle.
Review and Delivery are contextual. MCP and other clients must use the same
authenticated exact-revision contracts. Technical details and precision controls
are available on demand. No navigation action authorizes a render or publication.

## Qualification and open boundaries

Existing source tests in `tests/test_native_agents.py` cover revision changes,
stale updates and selection integrity; browser tests in
`tests/test_workspace_reviews.py` and `tests/test_media_first_browser.py`
exercise recall and explicit save with mocked authorized APIs. These do not
prove crash recovery, independent database integrity, production concurrency,
physical storage savings or device acceptance. Track durable working-state
checkpoints, complete history enumeration, read-time integrity verification,
retention and backup policy as separate backend work. No backend changes are
made by this visual migration.
