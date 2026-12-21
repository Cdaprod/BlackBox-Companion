# Assets rail registry

The browser registry in `blackbox-portable-dashboard.html` (`railRegistry`,
`railConcepts`, `railCapabilities`, `queryDefinedRail`) is the executable
definition for the parallel Assets presentation. It is declarative JavaScript
so the portable HTML remains self contained. This is a presentation query
registry over existing authenticated APIs, not a new catalog or index.
The server remains authoritative for source identity, revision, evidence and
access. No query grants acquisition, rendering, publication or rights.

## Admission and presentation

* **Defined:** an ID, title, strategy, capability, priority and ordering policy
  exist in the registry. Parameterized definitions require an authoritative ID.
* **Supported:** the required contract and browser adapter exist. Capability
  flags do not imply that a particular account has permission.
* **Eligible:** the authenticated endpoint succeeds and its rows pass the
  category predicates below. Errors and denied requests suppress the rail.
* **Populated:** at least two distinct eligible assets are returned (one for
  the private stock queue). Empty or unsupported rails are not shown.

Static, parameterized, configured retrieval and discovered definitions share
the same tile, playback, selection and horizontal window. Rails appear in
priority order; intentional overlap between rails is allowed. Within a rail,
source identity is asset ID plus revision, and a production is identified by
its immutable revision. Search hits for the same source collapse to the
highest ranked hit. A composition is included only when an exact constituent
source revision matches. No render is required.

The mounted page is eight tiles. Horizontal scrolling is native; More and
Previous move the bounded window. View all opens the same query in the grid.
Search is capped at 50 server hits; it is not an exhaustive catalog query.
The suggestion service returns a bounded review shortlist, compositions at 50, and relationship
lists at 12 per request. The stock queue uses its returned next offset and scans at most four empty windows per request.
Rail requests start near the viewport; posters retain the existing bounded
lazy queue. Page and horizontal offsets are retained in the browsing session.
The existing asset cache is bounded and cleared when launching Assets again;
fresh navigation or reload rechecks current evidence. Stock pages are
reauthorized on every request. There is no live subscription or durable
browser history. Stale revisions are not substituted.

A future authoritative saved topic matching a configured concept alias takes
precedence over its search rail. The current saved-clip API does not expose
review topics or stale status, so that capability is off. Suggested topics
are separately labeled and do not suppress configured searches.

## Executable mappings

| Definition | Query and eligibility | Ordering / provenance |
| --- | --- | --- |
| Workshop, Landscapes & nature, Engineering & electronics | `GET /api/media/search?media_type=video&limit=50&query=...` using the corresponding `railConcepts` phrase. Require a current ID/revision and a supported visual or speech description containing a configured concept term. | RRF score descending, node ID ascending; `bridge.native_agents.NativeAgents.search` → `bridge.retrieval` search. A score is rank, not confidence. Lexical fallback can still return matching evidence. |
| Spoken stories | Same search with the speech phrase; require `predicate=spoken_text` and at least 40 trimmed characters. | Same rank; recognized speech, not a claim of speaker identity or a complete story. |
| Private stock candidates | `GET /api/media/private-review-queue?profile=blackbox_stock&limit=8&offset=...`; require matching profile, private/personal scope, `private_review_only` and evidence ID. | `bridge.production` editorial `review_queue` order; follow `next_offset`. Rights remain unknown; no commercial clearance, render or publication is implied. |
| Suggested topic | `GET /api/media/interval-suggestions` → `discoveryTopics`; group current suggestions by `review_topic`, requiring multiple source IDs. Hydrate via `GET /api/media/card-context?asset_ids=...`, checking exact revisions; join `GET /api/media/compositions` by timeline source revision. | `bridge.quality.Quality.suggestions` and `rank_review_candidates` derive the topic from candidate concepts. It is a suggestion, not a saved user channel or verified classification. |
| Evidence collection | `GET /api/media/relationships/collections?kind=contextual_collection_candidate&limit=12`; resolve selected relationship ID and hydrate current source revisions via card context. | `bridge.discovery_plans.RelationshipLedger.list` validates current evidence and scope; persisted source order. This is an evidence candidate, not a user curated collection. |
| Recording session | Same relationship endpoint with `kind=recording_session_candidate&limit=12`; require candidate ID, capture start and current source revisions; hydrate with card context. | Ledger validates capture evidence; order by capture time then identity. Candidate membership does not establish a verified event. |

The search adapter joins matching source revisions to current saved
compositions using `GET /api/media/compositions`. It does not infer relevance
from a production title. Search observations retain their actual temporal
coverage; sampled evidence does not establish continuous footage.
Technical types remain available through the existing All assets,
Recordings, Compilations, Rendered, Moments and Kept filters.

## Defined, currently gated

| Category | Required authoritative contract before enabling |
| --- | --- |
| Continue watching / Recently watched | Durable revision-bound playback events, progress and last-played ordering. The existing page-local playback observations do not establish persistent history. |
| Recently added | Actual import or discovery timestamp and stable ordering. The catalog index orders by filename; indexing time is not import time. |
| Saved review topics | Persisted topic membership and revision validity. Current clip records do not provide `review_topic` or `stale`. |
| Favorites | Explicit favorite membership and membership time. Kept intervals are not favorites. |
| Recently edited / Recently kept | Durable activity timestamps and exact revision/interval references. Draft recall and virtual clip payloads alone do not establish user activity history. |
| Rediscover / Unexplored | Coverage-aware durable review and playback history plus trustworthy age; absence of a session event is not proof of no review. |
| Album / curated collection | Authorized PhotoKit album or explicit curated membership and stable member order. Evidence collections are not albums. |
| Project | Authoritative project membership and ordering beyond the existing Projects view. |
| People, aerial, cinematic | Appropriate scoped evidence or validated quality signals. Do not infer sensitive identity or invent a quality score. |
| Ready to publish / Previously submitted | Destination-specific validation and authorization, or exact provider submission receipts. Private stock review is neither. |
| Related footage | Existing seed discovery is available contextually from review; a persistent rail needs an explicit seed and its revision. |

Future adapters should implement the documented predicate and stable
tie-break before enabling the matching capability. Do not turn a flag on to
substitute guessed data. A saved semantic search can become a dynamic channel
only when its query and authorization are actually persisted; current saved
review topics are populated from saved clips, not automatically re-run searches.
