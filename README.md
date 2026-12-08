# BlackBox Companion

**Your footage already has a story. Find it, understand it, create with it.**

A local-first media intelligence and creator workspace for exploring a personal video library, discovering meaningful moments, preparing stock footage, and building new productions from existing recordings.

[Product status](docs/IMPLEMENTATION-STATUS.md) · [Architecture](docs/MEDIA-INTELLIGENCE.md) · [Getting started](#getting-started) · [Development](docs/CODEX-HANDOFF.md)

I built Companion because thousands of recordings should be more than files in a folder. I want to see the footage first, understand its context second, and decide what to create third.

## Discover your footage

Companion brings related recordings, suggested moments, semantic search and saved discoveries into one video-first workspace. The separate Media Library is for browsing the broader photo/video catalog. Existing observations, descriptions and embeddings are reused rather than regenerated simply because a card is opened.

The showcase is being refreshed against the latest application. The published screenshots below are **dated, genuine owner-library captures**, not current-build demonstrations. New captures will be embedded only after real-media visual verification.

### Discoveries

<!-- showcase:01-discoveries-desktop:start -->
<!-- showcase:01-discoveries-desktop:end -->

### Media Library

<!-- showcase:02-library-desktop:start -->
<!-- showcase:02-library-desktop:end -->

### Full-source media cards

<!-- showcase:02a-source-cards:start -->
<!-- showcase:02a-source-cards:end -->

### Inspect a moment

<!-- showcase:03-interval-mobile:start -->
![Owner footage: a sampled video interval with its real source frame, description and timestamped storyboard](docs/showcase/readme/03-interval-mobile.png)

*Actual mobile interval inspector, December 6, 2026 (historical UI). Sampled frames are evidence, not continuous playback or approved publishing metadata.*
<!-- showcase:03-interval-mobile:end -->

The current product direction includes an immersive shared card, semantic-first title, story timeline, source-aware preview and contextual descriptions. Native browser video previews are bounded and representation-dependent; the latest personal-media playback acceptance is tracked separately.

### Understand what the library knows

A durable catalog associates source revisions with timestamped observations, concepts, descriptions and model-specific embeddings. Local inference enriches missing evidence; SQLite is canonical and Qdrant is a derived retrieval index. Search uses stored intelligence rather than reprocessing the entire library.

Explore the [real embedding-space snapshot](docs/showcase/semantic-space-preview.svg), [Blender visualization tools](tools/blender/) and [hydration contract](docs/COMPANION-CONVERGENCE-AND-HYDRATION.md). The snapshot is historical; different embedding spaces are not directly comparable.

### Semantic search and related footage

<!-- showcase:04-semantic-search:start -->
<!-- showcase:04-semantic-search:end -->

### Related recordings

<!-- showcase:04a-related-recordings:start -->
<!-- showcase:04a-related-recordings:end -->

### Narrative candidates

<!-- showcase:04b-narrative:start -->
<!-- showcase:04b-narrative:end -->

### Compare footage side by side

<!-- showcase:04c-comparison:start -->
<!-- showcase:04c-comparison:end -->

### Inspect source metadata

<!-- showcase:04d-metadata-inspector:start -->
<!-- showcase:04d-metadata-inspector:end -->

### Native Library Agent

<!-- showcase:05-native-agent:start -->
<!-- showcase:05-native-agent:end -->

## Connect your stock portfolio

<!-- showcase:06-portfolio-desktop:start -->
![Owner BlackBox portfolio with actual submitted clips, thumbnails, metadata and account totals](docs/showcase/readme/06-portfolio-desktop.png)

*Actual owner portfolio, December 2, 2026: 59 submitted videos and $2,808.56 lifetime earnings. Historical account snapshot, not live totals.*
<!-- showcase:06-portfolio-desktop:end -->

Companion connects portfolio records, metadata preparation and transfer workflows without pretending to be the official BlackBox portal. Final submission remains subject to the official workflow.

## Create from your library

| Workspace | Purpose |
| --- | --- |
| Discoveries | Review suggested intervals, related recordings and narrative candidates. |
| Media Library | Browse the broader source catalog and inspect actual footage. |
| Semantic search | Find scenes by visual and descriptive context, not just filenames. |
| Composition | Assemble reviewable source-pinned sequences, trims and caption drafts. |
| Prepare footage | Review metadata, rights and technical requirements for stock submission. |

Composition rendering, original-quality access, metadata writeback and final publication retain separate authorization and acceptance gates. Inferred concepts and suggested intervals are not verified claims of chronology, rights or licensing eligibility.

### Composition studio

<!-- showcase:07-composition:start -->
<!-- showcase:07-composition:end -->

### Stock preparation

<!-- showcase:08-stock-preparation:start -->
<!-- showcase:08-stock-preparation:end -->

See the [media interface catalog](docs/showcase/CARD-SYSTEM.md) for the shared card anatomy and distinct presentation modes.

## How it fits together

```mermaid
flowchart LR
    A["PhotoKit / filesystem references"] --> B["Native agent and bridge"]
    B --> C["SQLite catalog and evidence"]
    C --> D["Local inference and retrieval index"]
    D --> C
    C --> E["Discoveries / Media Library / search"]
    E --> F["Review / composition / stock preparation"]
    F --> G["Explicitly authorized outputs"]
    C --> H["Private read-only MCP"]
```

- **Browser:** portable HTML, responsive media surfaces, authenticated bridge for library operations.
- **macOS:** native Swift library agent using PhotoKit and AVFoundation; local media access remains subject to OS permission.
- **Services:** Python/FastAPI, SQLite, local perception/embedding services, Qdrant and optional Ollama.
- **Integration:** private BlackBox inventory and scoped MCP access; no credentials or originals shipped with the app.

## Getting started

Open [the portable dashboard](blackbox-portable-dashboard.html) for standalone local-file preparation. Library intelligence, account synchronization and native playback need the self-hosted services and appropriate source permissions.

For a new installation, follow the [deployment and account setup notes](docs/README-HISTORY.md#container-deployment-on-cda-macbooklocal) as historical background and the [current commissioning handoff](docs/CODEX-HANDOFF.md) for supported procedures. Do not overwrite an existing database or native runtime to update the UI.

## Project documentation

| Document | What to read |
| --- | --- |
| [Implementation status](docs/IMPLEMENTATION-STATUS.md) | Verified evidence, limitations and outstanding work |
| [Media intelligence](docs/MEDIA-INTELLIGENCE.md) | Architecture and domain contracts |
| [Hydration](docs/COMPANION-CONVERGENCE-AND-HYDRATION.md) | Full-library readiness, scheduling and persistence |
| [Release acceptance](docs/RELEASE-ACCEPTANCE.md) | Actual-media commissioning and production gates |
| [Native preview](docs/BROWSER-VIDEO-PREVIEW-2026-12-07.md) | Representation-aware browser playback |
| [Codex handoff](docs/CODEX-HANDOFF.md) | Engineering continuation and current constraints |
| [Historical README](docs/README-HISTORY.md) | Preserved deployment, integration and milestone history |
| [Showcase policy](docs/showcase/README.md) | Owner-media capture, ordering, provenance and CI |

**Status:** actively developed; current runtime and actual-media acceptance are tracked in the linked documents. Companion is an independent creator tool, not an official BlackBox product.
