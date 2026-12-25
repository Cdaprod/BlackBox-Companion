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

The page size is eight tiles. Native horizontal scrolling automatically loads
adjacent pages near the mounted edge. At most three pages are mounted; spacers
preserve the geometry of evicted pages. A focused or active preview prevents
eviction until it is safe. Page geometry and scroll offsets are retained for
the browsing session. Stock pages are authorized again when loaded.
Browse ranked matches opens the same search in the grid. Search is capped at
50 server hits plus matching saved compositions; it is not exhaustive category
membership. There is no cursor or exhaustive search endpoint in this contract.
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
| Workshop, Landscapes & nature, Engineering & electronics | `GET /api/media/search?media_type=video&limit=50&query=...` using the corresponding `railConcepts` phrase. Require a current ID/revision and supported observation. A positive numeric `signals.semantic` admits a match without literal terms; otherwise require a lexical signal and a configured term in the observation. | RRF score descending, node ID ascending; `bridge.native_agents.NativeAgents.search` → `bridge.retrieval` search. Semantic cosine and lexical rank are retrieval signals, not authoritative classification or confidence. Semantic matches may be weak; inspect the evidence. Lexical-only fallback remains available. |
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

## Diversity and session stability

The browser samples the first eight ranked assets for configured queries,
and uses authoritative source IDs and revisions from relationship and suggestion
records for other candidates. Compilations contribute their constituent
identities. It greedily orders candidates by declared priority plus a penalty
of 100 times the fraction already covered; ties use the rail ID. A candidate
is suppressed when its sampled source set has Jaccard overlap of at least 0.8
with an accepted set and at least two shared sources. Unknown membership is
not treated as overlap. Private stock membership is not prefetched for ranking.
This is a bounded diversity heuristic, not a quality score or proof that two
complete categories are identical. The resulting order is held for the
current browser session while the definition IDs remain unchanged.

## Personalization contracts

The existing browser playback map is session-local and is not durable user
history. Existing saved compositions and virtual clips provide revision recall,
not user activity timestamps or saved semantic queries. Existing PhotoKit
metadata observations may contain a favorite flag, but do not establish a
current authorized favorite membership query. Library index order is not an
import timestamp. Evidence relationships are not curated collections.

Before enabling the corresponding definitions, the authoritative persistence
layer needs the following contracts (these are requirements, not existing APIs):

* Playback: authenticated owner, exact asset/revision, position, duration,
  last played timestamp, completion state and retention/deletion policy.
  Deduplicate progress updates and reject stale revisions.
* Favorites and collections: explicit owner-scoped membership, exact asset
  identity, membership timestamp and stable order; support removal and access
  revocation. PhotoKit albums additionally require authorized album IDs and
  current membership from the native provider.
* Saved topics: owner-scoped ID, title, query, search method, filters, query
  version and updated time. Execute the saved query against the current
  authorized catalog on each refresh; never store a shortlist as membership.
* Import history: authoritative provider import/discovery event and time,
  exact source identity and stable cursor. Indexing timestamps cannot substitute.
* Rediscover and unexplored: coverage-aware review and playback events plus
  trustworthy age. Missing events alone cannot prove unexplored status.

No browser local storage is used as a substitute for authenticated durable
personalization. These contracts require backend work outside this browser
presentation scope; the definitions remain gated until that work is verified.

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

### Issue #54: multidirectional browsing

* `rail:workshop`, `rail:nature`, `rail:engineering` and
  `rail:spoken_stories` execute separate ranked authenticated search queries.
  Current revision and supported evidence remain required. They are shortlists,
  not exhaustive membership.
* `session:<relationship_id>` uses the existing recording-session candidate
  endpoint; members require capture timestamps and are ordered by capture time.
  It does not claim a global recently-recorded feed.
* `rail:saved_productions` uses saved composition revisions. Playback and
  constituent identity remain governed by the existing sequence contract.
* `rail:played_session` uses actual browser playback events in this workspace
  only, re-resolving current references. It is not durable playback history;
  Continue watching remains gated.
* Find related footage explicitly selects a revision-bound seed and reads the
  existing seed-discovery endpoint. `related:<asset>:<revision>` displays
  current authorized visual neighbors as candidates, not verified events.
  Missing or stale evidence suppresses the rail. No acquisition is requested.
* Each rail uses its own bounded window and scroll position. The first visible
  rail anchors vertical restoration. The offline multidirectional review fixture
  supplies distinct query results, capture timestamps and a saved production;
  it is not evidence of production catalog coverage.
