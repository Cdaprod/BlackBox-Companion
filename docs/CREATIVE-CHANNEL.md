# Creative channel: Cut and Keep contract

## Compatibility-first product direction

Companion remains a source-referenced, incremental media intelligence and production system. A Cut is an additive presentation contract, not a replacement for retrieval, editorial profiles, private review, relationships, virtual clips, composition revisions, native playback or render admission.

Existing producer paths emit one or many source intervals into a common private Feed. A Keep stores the exact canonical Cut manifest in the persistent bridge database. A project is still an editable production revision; rendering and delivery retain their separate authority.

## Implemented vertical slice

- `GET /api/media/cuts/feed`: bounded projection of private destination review, saved current-evidence discoveries and current composition revisions. Kept exact manifest IDs are omitted; destination review pagination is independent of the limited narrative and composition lists.
- `POST /api/media/cuts/keep`: resolve the server-owned producer again, require the exact expected content digest, validate current source references, and insert an immutable JSON manifest. Repeated requests are idempotent. No client-supplied manifest is accepted.
- `GET /api/media/cuts/shelf`: list retained manifests, independently evaluate current source revision and registry availability, and preserve missing or changed sources without substitution. Original access is never asserted by reference availability.
- Assets > Discoveries > Your creative channel: common Cut presentation, ordered beat strip, source-by-source review using existing media cards, Keep and My Keeps. Existing discovery, private review and production views remain available.

The v1 manifest records a contract version, producer identity, title, director note, one or more exact integer-microsecond source intervals, source asset IDs and revisions, and available evidence/selection provenance. Composition Cuts retain the full immutable composition content including audio, captions, timeline and output settings. Unverified roles are explicitly unclassified. Destination proposals retain sampled evidence and unresolved clearance, not technical or creative quality assertions.

## Safety and persistence

The new routes use the existing operator authorization boundary. A Keep is a private database metadata write, never a source copy, scope designation, render, release, upload or publication. No change to PhotoKit access or indexing admission is required. The saved manifest is content-addressed independently from mutable availability states and its insertion timestamp. Retain and back up the persistent bridge database to protect Keeps; recipe retention does not ensure deleted originals or historical renderer binaries remain available.

## Second increment

The channel supports sequential source-interval playback using existing bounded browser previews, with explicit per-session cloud acquisition approval and cleanup. Fresh Capture projects recent UTC capture days and shared creator topics from current evidence. Story-role hypotheses are lexical evidence cues, not verified editorial judgments. Explicit reversible preferences are stored separately from immutable Keeps. Narrowing a beat in a non-composition Keep produces a new child Keep; parent recipes and other beats are unchanged. Composition timing remains under existing production controls.

## Third increment

The feed now applies bounded, profile-scoped reranking using explicit more/less preferences and shared descriptive terms. The score is a taste signal, not creative quality or confidence; candidates are never removed by it, and exact Cut identities remain unchanged. Later destination pages no longer repeat the first-page narrative and composition producers.

`GET /api/media/cuts/{parent_cut_id}/alternatives` returns up to eight distinct, current evidence-linked replacements with matching interval duration. `POST /api/media/cuts/replace` revalidates the selected alternative digest and stores a new child Keep, preserving all other beats and the original recipe. This is lexical descriptive retrieval, not vector similarity, verified continuous coverage or automatic source substitution. Composition edits remain governed by production timing contracts. The Shelf exposes alternate review and explicit replacement controls.

## Subsequent increments

Seamless composition playback, stronger semantic alternatives and ranking, daily/ambient channel delivery, historical runtime reproducibility and recovery/substitution for composition-specific settings require additional implementation. Existing native playback and production contracts should be reused, not bypassed. Do not score emotional reactions or rights from sparse frame evidence, and do not automatically grant permission to publish.
