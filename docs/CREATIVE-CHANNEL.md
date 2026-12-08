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

## Subsequent increments

Playback-first delivery, exact retained-interval playback, feed interleaving and recency, fresh-capture producer, story-role evidence, alternatives and immutable beat remix, opt-in reaction history, taste inference, historical runtime reproducibility and recovery/substitution require additional implementation. Existing native playback and production contracts should be reused, not bypassed. Do not score emotional reactions or rights from sparse frame evidence, and do not automatically grant permission to publish.
