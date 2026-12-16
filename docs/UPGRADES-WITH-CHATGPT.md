### BlackBox Companion — Production-grade architecture

I believe BlackBox Companion is at the stage where fundamental architectural consolidation will deliver substantially more value than continually adding individual features.

I’ve researched existing media-management systems, Apple-native frameworks, durable execution engines, embedded vector databases, and hardware-accelerated inference projects. I also inspected BlackBox Companion’s [implementation status](https://github.com/Cdaprod/BlackBox-Companion/blob/main/docs/IMPLEMENTATION-STATUS.md?utm_source=chatgpt.com).

The biggest opportunities are:

* Making catalog hydration a continuously reconciled system.

* Maximizing native Apple hardware utilization.

* Separating media processing from interactive application workloads.

* Establishing a unified media delivery and caching layer.

* Implementing reliable, recoverable background execution.

* Consolidating runtime installation, supervision, diagnostics and upgrades.

* Completing the intelligent media production pipeline from discovery through deliverable generation.

I would not rewrite BlackBox Companion. Its existing implementation, particularly PhotoKit integration, semantic relationships, metadata provenance, vector embeddings and composition contracts, is worth preserving.

Instead, I would adopt proven architectural patterns from established projects and selectively integrate their components.

### 1\. The current architecture is worth keeping

I also connected directly to the authorized BlackBox Companion checkout on your MacBook through Handoff Codex.

Verified local repository

### Cdaprod/BlackBox-Companion

Branch

main

HEAD

1749f708

Working tree

Uncommitted changes

Native Swift / PhotoKit agent

Python bridge and perception services

SQLite and Qdrant architecture

Existing MLX provider implementation

Browser previews and rendering modules

Progressive indexing and semantic reconciliation

Your convergence documentation already establishes SQLite as the canonical catalog and Qdrant as the derived retrieval index. It also identifies ThatDAMToolbox and media-sync-api as reference implementations rather than independent services to deploy.

That is the correct direction. I would preserve those decisions.

The underlying issue is not necessarily missing functionality. It’s ensuring that all of these capabilities operate cohesively, persistently and at production scale.

### 2\. Existing projects and frameworks worth adopting

These are the strongest candidates based on their applicability to Companion, rather than simply adding popular technologies.

![immich - Self Hosted](https://images.openai.com/static-rsc-4/tLPayoIeDX6Yc8PTr6GqC4SUSfVScYfF0ooRdoDHk0e5V7zFimi-5VJX2CL_r14Bw5_rxh9mKStgzVAAS1UvIesLNJDMU7E-A-RNfAJEGbNs5KL3l_OrgkXaQUvqxHdd67hET7AiZgqxhP3OQdGEiK2fuTwFQAH8AD6vPkgOnoTjHdBgxrNqGGoviQJ2dhwl?purpose=fullsize)

[Immich](https://github.com/immich-app/immich?utm_source=chatgpt.com) — Media processing architecture

Adopt its separation of API workloads, machine learning, thumbnail generation, transcoding and background job management. Use it as an architectural reference rather than replacing Companion.

Priority: Very high · Architectural reference · AGPL-3.0Immich +2

![Apple Open Source](https://images.openai.com/static-rsc-4/BIv6sGfUvqyNyI8VuvrmISmGBCAV7PN_5c2gN0CTwp71VV-lXa0Riil6ohYhDgIcC_nMZ7kVNcB_SKI2T463x2OhxF6nuWSrqBAWk1yBJXe5ALU4ZTu2PSpjas8FtVwlonGUw2qNr4X55HaGCxyDMsMo1phjZnKxY1CvJSKNnOpkLcQDoYX9thtiFbYDTytp?purpose=fullsize)

[Apple MLX](https://github.com/ml-explore/mlx?utm_source=chatgpt.com) — Native inference

Expand the existing MLX provider to support efficient batch inference, persistent model residency and shared-memory processing. MLX is specifically designed for Apple silicon.

Priority: Very high · Extend existing implementationApple Developer +1

![DBOS: Cloud-Native Operating System Company Raises $8.5 Million | Pulse 2.0](https://images.openai.com/static-rsc-4/vgz0aK1y0Sz9It6GBf2bA-cq_S86DDcmG2PifAMQ1H_dBd8LCqKoGvkjBMJc22zwVGjrzU7lkChbAg_GyXwCLXF5dHwHrwZhfEJBMDswIQ9w6bPrP2V3kZybDQKlht4P7Tr0WgBO_pR2caT06KzObl1aJ_IwvLM6uUjZfDHI1m9icQPMreCjvJ2QNtcXuxFB?purpose=fullsize)

[DBOS](https://github.com/dbos-inc/dbos-transact-py?utm_source=chatgpt.com) — Durable execution

Provides recoverable Python workflows, persistent queues and execution checkpoints. Supports SQLite without requiring an independent orchestration server.

Priority: High · Evaluate integrationDBOS Docs +1

![GitHub - dagster-io/dagster: An orchestration platform for the development, production, and observation of data assets. · GitHub](https://images.openai.com/static-rsc-4/m-3Xz7CXS7TbX97iEyBNQlhEnwuEa35k_-EnASKzWhXDd4yq6h2a4TzSY1QxYzcMciqn_OicURdWTTnACKG_NKaszJ86BeVf8qqF3nribTI2hOaAGl8xAsLu8_vhWldeVMoF2weoBQq_3NdNv94adsFoBSdSLlcmdt-DSpGyMVO5IYtYx_TQossF_hyJXDZp?purpose=fullsize)

[Dagster](https://github.com/dagster-io/dagster?utm_source=chatgpt.com) — Declarative asset reconciliation

Its declarative automation model is remarkably similar to what Companion needs for semantic hydration. It identifies missing derived assets and executes their dependencies.

Priority: Very high · Adopt architectural patternDagster Docs

![AWS Marketplace: Qdrant Vector Database - Annual Commit](https://images.openai.com/static-rsc-4/SL89gUZHksJuQ98FBh2AYfEI4Oxph1mq4A0UGavkHyMRwGmwVKKK9dcPwHdD1uBXK38lWoe_WDonlJrfwX5Zoji5nrWYrJOYMInQm_HAPnOFedS8kqNNOZ4AL_Yci65TRgNVZvxKZSurcpXrdwWD7uxlZR0jdBJgKPyCJE51-WZm5lXT9nGjUKfaB9vfV4nU?purpose=fullsize)

[Qdrant](https://github.com/qdrant/qdrant?utm_source=chatgpt.com) — Retrieval optimization

Retain the existing database. Optimize batch upserts, payload indexing, background segment optimization and reconciliation against SQLite.

Priority: High · Existing infrastructureQdrant +2

![PySceneDetect](https://images.openai.com/static-rsc-4/mAnhvddKjqVG9gvWW7cow62pwtzLCLsgBhWwGjHy23u4jmpfHFOwo3thNSF7Q5-0nY02qP2MyvVeMuB_-MllkieAxdGSqIxcafPKd35ol56gNLKkfE7UP9bxNubYq05RsLIKMVuJYVmmGJ1WmvK7_QBooCuvZwB0ZPq5gbV0KNnV5ft-L_RrD8lUmdGQORPh?purpose=fullsize)

[PySceneDetect](https://github.com/Breakthrough/PySceneDetect?utm_source=chatgpt.com) — Temporal segmentation

Detect shot boundaries, visual transitions and significant changes. Useful for intelligent sampling, stock-footage qualification and suggested intervals.

Priority: High · Evaluate integrationPySceneDetect 0.7.4 documentation +1

![TanStack Brand Assets](https://images.openai.com/static-rsc-4/2TPqYIcln0ECX8YVZzr_j1t0n9kCZSo4YxjgCrSP1FOYZBzuwrJTgsEllw2kGhoRJ4LsVe4Xgb6K79aNbZeMTBgK29N152-eXDxEeyR70YV9aE_cseUgfEfHNZNdcNab7-LQa-2pREzgqadCltU6uD_QI8JmeDR1ZS1GwdGdWMjxFXR0DQirvVlSEqGKT8MQ?purpose=fullsize)

[TanStack Virtual](https://tanstack.com/virtual/latest?utm_source=chatgpt.com) — Media library virtualization

Efficiently render a large media grid without creating tens of thousands of DOM elements. Evaluate its framework-independent virtualizer against the existing library grid.

Priority: High · Frontend optimizationTanStack Virtual Docs

![CNCF OpenTelemetry Live](https://images.openai.com/static-rsc-4/R8XXAWLEro-XSJYVFlTdvwIaVarwkQIFHVnSgd59Ej-pNuvN6O-LORnribeCcDJTOhJQ_5HuNkqBJP1IVNVZS9yb1kjt2xqgNXpUUwPuoKvev1hLW0fu4UqrYmDHOVzzDZXelBwXC_UbQyVN6khPff4naZzJU08RZAoOIlfnTsXRH5VpUSCIJXr6jYQgoGE1?purpose=fullsize)

[OpenTelemetry](https://opentelemetry.io/?utm_source=chatgpt.com) — Operational observability

Instrument processing latency, distributed request traces, resource utilization and failures across Swift, Python, Docker and browser services.

Priority: High · Production instrumentationOpenTelemetry

### 3\. The target architecture

I would evolve Companion into a local-first media intelligence platform with five primary execution domains.

Proposed consolidation of existing services and additional execution contracts.

The most important component in this diagram is the Catalog Reconciliation Engine.

Everything else should ultimately serve its declared state.

### 4\. Build a declarative hydration controller

This is where I would apply concepts from Kubernetes controllers, GitOps and Dagster.

Instead of continually instructing Companion to generate missing vectors, Companion should maintain a permanent understanding of what is missing.

Every authorized asset revision should have a declared hydration specification.

### Media asset hydration dependency graph

Illustrative dependency structure. Existing L0–L3 contracts should remain authoritative.

A proposed configuration contract could look like this:

`/config/hydration-policy.yaml`

```yaml
apiVersion: companion.cdaprod.dev/v1alpha1
kind: HydrationPolicy

metadata:
  name: exhaustive-video-hydration

spec:
  selector:
    mediaType: video
    revision: current
    authorization: granted

  desiredState:
    sourceMetadata: required
    poster: required
    storyboard: required
    description: required
    keywords: required
    qualityAssessment: required
    suggestedIntervals: required

    embeddings:
      L0: required
      L1: required
      L2: required
      L3: required

    relationships:
      enabled: true

  reconciliation:
    enabled: true
    intervalSeconds: 30
    preserveExistingEvidence: true
    resumeAfterRestart: true
    invalidateStaleRevisions: true

  admission:
    cloudRetrieval: explicit
    metadataMutation: denied
    publication: denied

  resources:
    scheduling: adaptive
    prioritizeMissingLayers: true
    sharedFrameAcquisition: true
    persistentModelResidency: true
```

The controller continuously calculates:

```text
Desired state - Verified actual state = Work remaining
```

This means:

* Restarting the application does not restart hydration.

* Changing a model invalidates only affected derived records.

* Missing L-layer vectors are automatically scheduled.

* Failed jobs remain visible until resolved.

* New videos automatically enter the pipeline.

* Existing valid evidence remains intact.

* The UI no longer dictates which assets receive processing.

The operator shouldn’t have to manually initiate backfills during normal operation.

### 5\. Make inference genuinely hardware-native

The previous encoder measurements and the documented 16 GB unified-memory MacBook make resource efficiency particularly important.

I would pursue a shared native frame pipeline.

PhotoKit / AVAsset

Authorized source resolution

AVAssetReader + VideoToolbox

Hardware-assisted decoding where supported

Shared pixel-buffer pipeline

CVPixelBuffer · Metal · Bounded frame cache

MLX

Vectors

Vision

Analysis

Previews

Derivatives

Apple’s VideoToolbox provides direct access to hardware video encoding and decoding capabilities. PhotoKit provides native AVFoundation asset retrieval and thumbnail caching. Apple Developer Documentation +1

I also found an especially relevant project:

[AmiraniLabs/mlx-video](https://github.com/AmiraniLabs/mlx-video?utm_source=chatgpt.com)

Its advertised capabilities include:

* Native AVFoundation video decoding.

* Metal-based preprocessing.

* Batched clip sampling.

* MLX integration.

This deserves an isolated compatibility and performance evaluation against our current sampling implementation. GitHub

The goal is to approach decode once, consume many times, instead of independently extracting and transferring essentially identical frames for captions, embeddings, thumbnails and temporal processing. True zero-copy behavior would need to be verified across each framework boundary.

### Throughput requirements

Your previously established target of 7,000 vectors per hour should become an explicit performance benchmark.

### Catalog hydration throughput simulator

Target vectors

Existing vectors

Sustained vectors/hour

7,000

Illustrative vector coverage

6.7%

Remaining vectors

### 168,000

Estimated processing time

### 24.0 hours

Vectors per second

### 1.94

Daily processing capacity

### 168,000

Idealized sustained throughput without interruptions. Starting values are historical estimates, not live production counts. Vector count alone does not establish asset hydration completeness.

The production scheduler should measure committed vectors, not just inference requests, and account for distinct assets, layers, intervals and revisions.

### 6\. Create a unified Media Resource Provider

This could become one of the most valuable reusable components in your entire software ecosystem.

The current app already contains several relevant modules, including `apple_representations.py`, `browser_previews.py`, `photo_thumbnails.py` and `preview_cache.py`.

Rather than continually expanding those independently, establish a common provider interface.

Media Resource Provider

Canonical identity · Revision · Representation

PhotoKit

Local filesystem

MinIO / S3 API

BlackBox portfolio

Unified representation contract

Original

Poster

Thumbnail

Proxy

Storyboard

Stream

The frontend should never need to understand whether a media resource originated from PhotoKit, a filesystem, object storage or BlackBox.

Each provider should expose its supported capabilities, authorization requirements, revision identities, availability and delivery methods.

This would also allow Companion to eventually support external media libraries without becoming exclusively dependent upon Apple Photos.

### 7\. Make Companion an installable macOS product

Your recurring LaunchAgent, runtime relocation, encoder registration and Docker restart problems indicate a need for a unified product lifecycle manager.

I would create Companion Runtime Manager, distributed as a signed macOS application.

Apple already provides the Service Management framework, including `SMAppService`, to register and manage persistent background helpers with user-visible authorization. Apple Developer Documentation +1

### Companion Runtime Manager

Proposed operational control panel

PhotoKit Agent

Permissions and library availability

Perception Engine

Model residency and inference throughput

Catalog Controller

Hydration and revision reconciliation

Companion Bridge

Authenticated application API

Qdrant

Vector consistency and indexing health

Media Gateway

HTTPS and resource delivery

Runtime recovery

Diagnostics

Release management

Version rollback

It should own:

* Runtime discovery and installation.

* Versioned release manifests.

* Startup dependency ordering.

* Health checks and readiness checks.

* Controlled upgrades and rollback.

* Database migrations and backup verification.

* macOS background-item registration.

* Photos authorization diagnostics.

* Disk and memory pressure management.

For public distribution, use Developer ID signing and Apple notarization rather than relying on ad-hoc executable builds. Apple Developer Documentation +1

Eventually, installing Companion should require one installer, not manually commissioning individual Python and Swift components.

### 8\. Turn the hydration monitor into a permanent operations dashboard

The application should report completeness per subsystem and semantic layer.

For example, the repository documents the following historical baseline on December 7.

Historical recorded coverage · 17,065 authorized videos

L0

301 / 17,065

1.76%

L1

15 / 17,065

0.09%

L2

0 / 17,065

0.00%

L3

3,033 / 17,065

17.77%

Dashed marker: existing 80% minimum per-layer presence target. These are historical asset-level counts, not current runtime measurements.

In addition to coverage, the application should report:

| Operational metric            | Purpose                             |
| —————————— | ———————————— |
| Vectors committed/hour        | Actual indexing throughput          |
| Distinct videos hydrated/hour | Meaningful catalog progress         |
| Frame acquisition latency     | Identify PhotoKit bottlenecks       |
| Inference batch utilization   | Detect accelerator underutilization |
| Model loading time            | Detect unnecessary model eviction   |
| SQLite commit latency         | Identify persistence contention     |
| Qdrant synchronization lag    | Detect missing retrieval records    |
| Poster cache hit rate         | Measure browsing readiness          |
| Failed and blocked jobs       | Identify persistent processing gaps |
| Runtime release identity      | Prevent stale deployments           |

This is the kind of dashboard that makes autonomous development and maintenance much more effective.

### 9\. Proposed production milestones

| Milestone | Objective                                   | Priority |
| ——— | -—————————————— | ——— |
| PROD-01   | Canonical hydration controller              | Critical |
| PROD-02   | Durable dependency-aware execution          | Critical |
| PROD-03   | Shared native media acquisition             | Critical |
| PROD-04   | Adaptive cross-asset inference batching     | Critical |
| PROD-05   | Qdrant and SQLite consistency               | Critical |
| PROD-06   | Unified media resource provider             | High     |
| PROD-07   | Virtualized media experience                | High     |
| PROD-08   | Operational telemetry                       | High     |
| PROD-09   | Runtime manager and recovery                | High     |
| PROD-10   | Backup, restore and migration testing       | High     |
| PROD-11   | Signed installer and release management     | High     |
| PROD-12   | Real-media end-to-end production acceptance | Critical |
| PROD-13   | Destination-specific publishing adapters    | High     |

### Proposed release acceptance targets

These are engineering targets to benchmark, not claims about current performance.

| Capability               | Target                                                |
| ———————— | —————————————————— |
| Vector generation        | 7,000+/hour sustained                                 |
| Per-layer coverage       | 80% minimum, progressing toward 100% of eligible work |
| Warm semantic search     | Under 300 ms P95                                      |
| Cached poster delivery   | Under 100 ms P95 on local network                     |
| Browser rendering        | Responsive scrolling at 60 FPS where supported        |
| Crash recovery           | No loss of committed work                             |
| Restart recovery         | Automatic                                             |
| Duplicate processing     | Idempotent commits                                    |
| Authorization violations | Zero                                                  |
| Installation             | Single guided installer                               |
| Cloud processing         | Optional, not required                                |

### 10\. Reuse your own software ecosystem

Your existing projects should converge around Companion instead of evolving into competing applications.

| Existing project               | Contribution                                               |
| —————————— | -——————————————————— |
| BlackBox-Companion             | Primary product                                            |
| media-sync-api                 | Hydration, synchronized snapshots and media delivery       |
| ThatDAMToolbox                 | Design system and asset presentation                       |
| Media-Indexer-Stdlib-Prototype | Lightweight ingestion and processing patterns              |
| stock-video-metadata           | Metadata generation and validation                         |
| Handoff Codex                  | Engineering continuity, runtime inspection and maintenance |

I would extract reusable libraries where there is genuine duplication, but not introduce separate network services merely to achieve modularity.

### 11\. What I would not introduce yet

I would avoid Kubernetes, Kafka, Elasticsearch, another vector database, another independent media registry, a mandatory cloud inference service or a complete frontend rewrite.

Your existing MacBook has finite unified memory. Every additional persistent process needs to justify its resource consumption.

Production-grade software is not necessarily software with more infrastructure. It is software whose behavior is predictable, recoverable, measurable and reproducible.

### 12\. The next instruction for Handoff Codex

I would use the following as the next development directive.

# BlackBox Companion — Production Architecture Convergence

Continue development in Cdaprod/BlackBox-Companion.

Implement the next production-grade architectural milestones through incremental, verified changes to the existing application.

**Primary objective:** Establish a self-reconciling, local-first media intelligence and production platform that requires no manual intervention for ordinary catalog hydration, missing-vector repair, derived media preparation, or recoverable background processing.

Preserve the existing PhotoKit, Swift, Python, SQLite, Qdrant, MLX, MPS, Docker and Caddy architecture.

Research and selectively adopt applicable patterns and components from Immich, Dagster declarative automation, DBOS durable execution, Apple VideoToolbox, MLX Video, PySceneDetect, TanStack Virtual and OpenTelemetry.

Prioritize:

1. Declarative, revision-bound catalog hydration and missing-layer reconciliation.
2. Durable dependency-aware scheduling with idempotent commits.
3. Shared native frame acquisition and hardware-assisted decoding.
4. Adaptive cross-asset microbatching and persistent model residency.
5. Sustained vector-generation throughput and per-layer coverage.
6. Unified media representation and delivery contracts.
7. Persistent operational metrics and resource-pressure instrumentation.
8. Runtime lifecycle management, crash recovery and version consistency.
9. Completion of actual end-to-end production workflows.

Inspect existing implementations before introducing new modules or dependencies. Reuse and consolidate existing capabilities wherever possible.

Do not regenerate valid embeddings unnecessarily, replace canonical storage, introduce competing registries, or discard existing evidence.

Benchmark actual production throughput and report committed vectors, distinct asset coverage, failure rates and bottlenecks.

Preserve authorization boundaries and require separate approval for protected media operations, metadata mutations, publication and other gated production actions.

Maintain independently executable regression tests, preserve unrelated working-tree changes, document architectural decisions and commit coherent verified increments.

Do not claim production readiness based exclusively on synthetic fixtures or successful job completion counts.

My recommendation: Make the declarative catalog controller, native shared-frame pipeline and runtime manager the three principal architectural investments.

Together, they address the persistent problems with incomplete hydration, missing vectors, inconsistent media delivery and stale runtimes without discarding the considerable amount of engineering already completed.

Verification limitations: I inspected the actual local repository, its file structure, Git status and selected architecture documents. The working tree contains ongoing modifications. I did not modify any files, install dependencies, benchmark the proposed external libraries or query live catalog counts during this research. The external integrations and acceptance targets are recommendations, not verified implementations.