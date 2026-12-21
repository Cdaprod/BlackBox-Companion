# Visual-centric media experience — product migration contract

> **Status:** Design and acceptance specification; not a claim that the UX has been implemented or physically accepted.
>
> **Baseline:** commissioned `189fcdd`, documentation `75a92f9`.
> **Coordination:** merged spatial explorer #11, merged spatial refinement #12, stacked composition editing PR #13, issues #4–#10, EDIT-04, MCP-01, UI-01.
>
> **Product principle:** BlackBox Companion is a media experience powered by an editorial engine, not an editorial engine that happens to display media.

## 1. Intent and authority

Migrate the existing UI incrementally from backend-engine affordances to a visual media library, discovery, review, composition, preparation, delivery, and recall experience. Apply the Strangler Fig pattern; preserve established navigation, authenticated contracts, CSS tokens, media ownership, render/rights controls, source revisions, and rollback. Reuse existing code, especially `attachImmersiveMedia`, `mediaAssetCard`, `decorateSceneGroup`, the native shared playback and composition review, and improvements in merged PRs #11 and #12. Reconcile open stacked PR #13 before touching the composition timeline: no duplicate implementation or accidental overwrite of its branch.

**User flow:** Browse → Discover → Review → Keep → Compose → Prepare → Deliver → Recall.

Each step must answer a user's question through media and contextual actions, never demand knowledge of grant IDs, leases, internal execution strategies, embedding vectors, resource ledgers or render-plan identifiers. Technical data remains available in advanced diagnostics, without becoming the default visual hierarchy.

## 2. Mandatory visual system

- **Photography first.** Original photographs, posters, scenes, and actual validated media are the largest surfaces. Avoid admin dashboards, overframed tiles, repeated nested cards, visual noise, fake graphs and oversized badges.
- **Space and geometry.** Respect existing spacing/typography tokens, intentional imagery aspect ratios, stable intrinsic sizing, aspect-aware cropping/containment, visually deliberate negative space and consistent corner geometry. Preserve existing successful multi-clip layouts. Reserve perspective for genuinely related scenes (per #12), not every image.
- **Action placement.** Place Play/Expand on the media; Keep/Bookmark with the asset identity; Add to Composition in review/selection context; trim/reorder/remove on the scene/timeline; Prepare at the composition→destination transition; Download/Export/Deliver beside the validated finished media. One clear primary action; contextual secondary controls. No always-present button farm.
- **Mobile and desktop.** At 320, 390, 430, 768 and 1440 CSS px, no clipping, horizontal overflow, obscured CTA, unstable grids, inappropriate padding, tiny icon touch targets or stranded metadata. Honor keyboard, focus, touch and reduced motion.
- **Truthful media state.** Poster/sample/description is not an authorized original stream. Clearly distinguish playable original, cached sampled preview, interval, synchronized multitrack preview, final rendered output, unavailable, retrieval-required, stale, revoked and archived media.

### 2.1 Borderless poster → player → expanded review

The poster **becomes** the player inside the *same* surface (same grid slot, bounds, aspect-ratio box, radius, layout and selected asset). Zero new border, padding, black boxed player chrome or layout shift. Native browser video when authorized; sampled previews remain clearly labeled as sampled, not continuous playback. Contextual controls overlay the active video and disappear from inactive posters. A growing/expanded viewer must preserve asset identity, exact source interval, playhead, selection, scroll/focus and return path; reuse the existing playback owner rather than creating competing sessions. Expansion is spatially continuous where supported and accessible with reduced motion. Rapid switching cancels old sessions, offscreen media releases resources; stay within established decoder, DOM, cache, transfer and authorization budgets.

**Acceptance:** Real asset poster and playable video occupy identical measured rectangle (or explicitly documented intentional full-bleed reframe); inline Play does not open a modal; expanding/closing preserves playhead and scroll; one active playback owner; no sound/video leakage or extra original acquisition; keyboard/mobile access verified. A screenshot alone is not enough: run interaction tests and record geometry before/after.

### 2.2 Library, Curated and discovery

Reuse current Media Library navigation, all media, albums/PhotoKit memberships, bookmarks, Curated and candidate recommendations rather than creating another catalog. Build a photographic browsing hierarchy with contextual semantic/temporal insights. Group recordings by actual indexed relationships with explicit order confidence; sampled strips and text overlays must identify provenance without inventing continuous video, audio waveforms or event chronology. Hide implementation metadata until inspection. Keep card identity stable through pagination, selection, playback and review.

### 2.3 Composition is media, not a form

Reuse earlier multi-clip design and merged #11/#12 contracts plus stacked #13 direct timeline work: a dominant composition viewer, proportional photographic sequence, selected clip context, exact temporal controls, dialogue/picture tracks, then one transition to Prepare. Scrub, source trim, reorder, selection, duration mapping and persistence all retain exact revisions and existing API. Do not reinvent the timeline editor alongside #13. Sequential slideshow is never described as synchronized multi-track playback. Existing native review, saved drafts and immutable revision contracts remain authoritative.

### 2.4 Prepare, deliver, recall

The final media and destination-specific framing dominate Preparation. Destination/profile selection communicates personal landscape, YouTube long-form, Shorts portrait and independent single-interval stock without exposing codec flags as the first step. Show real source availability, duration fit, commercial rights blockers, actual render/validation status, workspace estimate, profile version and authorizations contextually. Finished outputs use the same media viewer, with explicit download/approved delivery, receipt, retention, cleanup, and metadata recall. No fake availability, rights clearance, publishing status or broken playback of released bytes.

## 3. Visual references — recover exact assets, do not fabricate

Owner previously discussed an image reference package `blackbox-ux-references.zip` with `01-home.png`, `02-discovery.png`, `03-review.png`, `04-composition.png` and `05-delivery-partial.png`. **Their bytes have not been located in the GitHub branch or verified by this commit.** Recover them from original project/owner source before uploading and embedding. Do not create synthetic replacements labeled as originals or claim attached images prematurely.

Also reuse the actual design references already in issues #7, #8, #9 and related issue commentary, and examine the latest component screenshots and layouts for merged #11/#12 and open #13. Existing composition visual work has precedence over generic inspiration.

Reference-to-dynamic binding matrix (replace conceptual names with verified code paths/selectors/queries and canonical identities):

| Visual object | Existing authoritative backing |
|---|---|
| Poster | Current indexed representation; explicit preview state |
| Borderless video | Existing authorized shared video owner / ranged media delivery |
| Scene thumbnail | Exact sampled source interval and timestamp |
| Related scene | Existing discovery/group evidence and relative order |
| Album / bookmark | PhotoKit album membership / existing saved reference |
| Composition strip | Immutable draft, source revisions, exact interval |
| Synchronized preview | Existing multi-track composition review |
| Destination | Creator profile and destination policy version |
| Finished media | Actual validated output and hash |
| Upload / history | Provider capability state, exact transfer and receipt |

For each illustration include layout, object semantics, actual query/selector, loading/error/revocation, touch+keyboard behavior, geometry, and acceptance proof. Avoid hardcoded fixture media or fake platform data in production.

## 4. Acceptance and existing issue boundaries

**EDIT-04 / issue #10:** Earlier 3s live artifact decoded for personal landscape, YouTube landscape and Shorts portrait, but preferred durations failed, independent stock was correctly blocked for multitrack, and rights remain unverified. Complete eligible destination-fit and genuine independent stock output checks; separate local export from remote upload, publication and commercial clearance. Issue #8 owns Discover/Keeps/Prepare/History UX and creator profiles. Issue #9 owns OAuth, connected account identity/capabilities, resumable transfer, external provider receipts and visibility. Proposed second empty YouTube channel may later serve *Private* upload testing, but no channel connection or upload authority is implied; no silent Unlisted/public visibility.

**MCP-01:** Server previously exposed 48 operator and 12 scoped read tools; connected ChatGPT client still showed six portfolio tools. Reconcile and qualify server-side registration and scoped permissions, then present owner-side connector-refresh as explicit acceptance action. Do not claim connected qualification from server tests.

**UI-01:** Verify physical interactive Mac and iPhone experiences, not just Chrome touch emulation. Use actual authenticated playback/selection; visually compare desktop and phone screenshots alongside automated geometry, interaction and browser regressions. Report missing physical evidence separately. Preserve signing, deployment, EDIT-03 production sample-fidelity acceptance and the commissioned 256-source offline-qualified engine.

**Safety and governance:** No production acquisition, render, provider connection, network upload, publication, rights assumption, source modification or deployment without existing explicit authorization. Do not relax 96 MiB reordered staging or any grant limits. Never conflate simulated results with actual provider/device acceptance. Keep objective gates Partial until evidenced.

## 5. Required PR visual review and work sequencing

1. Reconcile current `main`, existing branch stack (#11 merged, #12 merged, #13 still open at creation), Handoff objective, style tokens and current navigation. Keep PR #13's changes intact and avoid conflicting edits; restructure PR base/stack only after verifying.
2. Recover real cropped images and existing reference URLs. Add assets under `docs/ux/references/` only after confirming exact original bytes; embed in PR Markdown. Link existing remote image references without falsely claiming they were copied.
3. Inventory/reuse actual UI components, active media ownership, selector/query wiring and original multi-clip designs in `docs/ux/DATA-BINDINGS.md`, not invented APIs.
4. Implement in small migration slices: library poster/player → expanded review → discovery → composition integration with #13 → destination deliverable UI. Preserve old routes until parity.
5. For each slice record original reference, before/after actual desktop+mobile screenshots, 320/390/430/768/1440px geometry, button placement, asset framing, border/radius, overflow, player continuity, focus/keyboard, playback ownership, and actual output identities. Require *visual* acceptance as well as code tests.
6. Continue independent acceptance fixes for EDIT-04, MCP-01 and UI-01 without expanding authorization; document blocked owner actions. Commit small qualified updates and preserve rollback. No CI polling or owner 'next' prompts between independently actionable units.
7. Update PR with embedded verified images, implementation matrix, screenshots, test commands/results, exact commits, open blocks and issue checklist. Do not mark screenshots as physical-device proof, or close acceptance goals from fixtures alone.

## 6. Definition of done

Someone unfamiliar with the backend can open Companion, see meaningful media, play directly within poster bounds, expand without losing context, explore related footage, Keep, build a photographic multi-clip composition, Prepare a destination, review/download validated outputs and recall the work — without needing to learn backend engine vocabulary. All actions remain anchored to real media, existing authorization and revision-aware persistence. Preserve original UX investments. A technically passing backend is insufficient when button placement, shape, space, typography, or player continuity is visually wrong.

## PR 51 implementation checkpoint

The hosted dashboard opens the parallel Media workspace after authentication. The
workspace menu retains legacy routes. Existing APIs, authentication, render grants
and the native service remain in use. This is not a production or device receipt.

| Surface | Binding and behavior |
|---|---|
| Home | `MediaFirst.home` uses `GET /api/media/compositions` for saved productions and revision-bound source thumbnails. |
| Discovery | `MediaFirst.discover` pages `GET /api/assets` and searches `GET /api/media/search`. Selection retains identities and evidence, not media elements, across pages. |
| Review | `mediaAssetCard` and `attachImmersiveMedia` retain the same player in review. The bounded browser preview and approval path remain in use. In/out controls select a range; keeping it uses `POST /api/media/clips`. |
| Composition | `openCompositionSource` moves the existing direct editor into the new surface. Its sequence, trim, reorder, playback and save contracts remain authoritative. Kept intervals can be added by clip ID. |
| Delivery | Saved revisions and destination choices use existing composition history and `destinationArtifactReview`. Opening a destination does not authorize a render, upload, rights claim or download. |
| Legacy | The workspace menu retains Portfolio, Asset tools, Media Library, Preparation, Transfers, Account and Settings. |

### Reference and acceptance evidence

The owner supplied five conceptual screen screenshots and a second set showing
the same screens with binding placeholders. They establish the intended layout
and interaction hierarchy. These are conversation screenshots, not the original
cropped PNG package named above; no screenshot is used as product media.

Browser qualification uses generated local video and mocked API responses.
It checks 320, 390, 430, 768 and 1440 CSS pixels, legacy navigation, in-place
playback geometry and playhead continuity, selection across pages, kept interval
recall, and destination selection without execution. It does not establish
physical iPhone acceptance, real source availability, output fidelity or provider
upload. Existing rendering, rights and physical-device gates remain Partial.
Stock eligibility and commercial approval remain separate from destination selection.

Review sheets: [mobile](media-first-mobile-review.png) and
[desktop](media-first-desktop-review.png). Both show the legacy surface and five
new surfaces using generated test video and mocked API responses. They are
browser evidence, not physical-device or production acceptance.

The combined browser and OAuth regression run passed 25 tests:
`python -m pytest -q tests/test_media_first_browser.py tests/test_youtube_transfer.py tests/test_composition_workspace_browser.py tests/test_spatial_refinement_browser.py tests/test_authentication_browser.py --tb=short`.

The OAuth HTTP fixture uses an in-memory account boundary for upload protocol
tests and exercises rejected OAuth exchange and consumed state separately. It
does not fabricate a provider token response or use real credentials.

## PR 51: spatial visual review

The focused stages now use contextual header navigation. Workspace shortcuts and
legacy routes remain in the menu. Desktop discovery uses a wider grid; review
places the player and range beside a contextual inspector. Desktop composition
uses the existing sequence editor with a bounded source rail and clip inspector;
mobile stacks the same editor. Only actual clip imagery and timing are shown.
Delivery carries the saved revision forward automatically. When the existing
render history supplies a verified output, its player occupies the dominant
preview; otherwise the source poster is explicitly labeled.
Saved sequence review exposes the existing Mac playback controls and their
separate confirmation and status checks. This does not start native playback
or imply browser sequence playback.

For local visual review, use `tests/capture_media_first_visuals.py` with four
local JPG/MP4 pairs and an output directory. Optional reference files are
`01.png` through `05.png` and `02-mobile.png` / `02-desktop.png` (likewise
03 and 04). The script captures 390×844 and 1440×900 viewports, full pages,
action viewports and reference comparisons for each surface, with an
`index.html` for browsing the results. It intercepts all
requests and uses only local fixtures. The review run used locally generated
playback from system photographic imagery; screenshots and source images stay
in the local `.runtime/media-first-visuals/captures` review directory because
the system imagery is not cleared for repository distribution. Reference crops
come from the owner’s chat screenshots, not original design files.
The delivery capture uses a simulated render receipt for a local video; it
does not establish production validation or rights clearance.

Browser qualification remains distinct from physical-device and production
acceptance. No production render, acquisition or deployment was performed.

## PR 51: shared presentation refinement

The parallel architecture and spatial layout remain in place. Visual acceptance
is still open.

| Presentation | Implementation |
|---|---|
| Media surface and transport | `companionMediaSurface` binds the same accessible play, seek, audio and fullscreen controls to existing source, editor and validated output videos. It does not acquire media. The existing playback owner remains responsible for authorization and source lifetime. |
| Selection and discovery | Poster interaction selects the exact revision; compact hover/focus playback and selection controls remain keyboard accessible. Search, category tabs, current-page counts and the contextual review action share the photographic grid. Kept intervals use the existing saved clips and current source revisions. |
| Review | The same player moves into review and back. Trim handles and precise times use the existing interval state. |
| Composition | The existing editor shares the transport. Desktop budgets viewer height against the viewport and places source timing in the clip inspector; mobile restores the stacked layout. |
| Delivery | Production readiness groups status, validated download actions and contextual inspection. Render authorization and history remain in the advanced disclosure. The legacy panel is restored on exit. |

Local capture instructions remain in `tests/capture_media_first_visuals.py`.
The refinement review gallery is in the maintained checkout at
`.runtime/media-first-visuals/refinement-captures/index.html`. It includes
viewport, full-page and action captures beside the available earlier owner
reference crops at 390×844 and 1440×900. The latest schematic was supplied in
chat; its file was not available on the checkout host for a separate crop.
Photographic fixtures and screenshots remain local. API responses and the
validated delivery receipt are simulated.

Browser coverage checks poster selection, saved interval binding, same-element
playback through review and fullscreen, seek, absence of native controls,
desktop editor action visibility and delivery history isolation. These checks
do not establish physical-device acceptance. Review the captures against the
references before granting visual acceptance; PR 51 remains draft.

## PR 51: direct manipulation workspace

The focused composer now uses a viewport shell with a flexible viewer, a
locally scrolling timeline, contextual tools and a persistent save action.
The legacy editor remains available. Timeline gestures use pointer capture:
drag the playhead to scrub, drag the selected clip edges to trim, or drag a
clip to reorder. Split, remove, duplicate and undo operate on the selected
clip. Zoom and horizontal navigation stay within the timeline. Arrow keys
adjust the playhead or trim handles; Alt+arrow moves a clip. Precise times
remain available as a secondary control.

Trim geometry and seeking are transient until release. Cancellation restores
the prior interval. Edits are saved using the existing revision-bound
composition contract; undo is local to the current editing session. Playback
uses the existing media owner and seeks only an already authorized video.
The optional Audio control reads measured evidence for at most 30 seconds of
the selected source. Missing bins remain gaps; no waveform is synthesized.
Saved caption cues remain visible in the existing saved-sequence review.
The active draft editor does not yet edit caption tracks.

For recordings, add `--record-interactions` to the existing
`tests/capture_media_first_visuals.py` command. The script records browser
playback, expansion, scrubbing, trimming, split, removal, undo, reorder and
zoom against local playable fixtures. The local review gallery is
`.runtime/media-first-visuals/immersive-captures/index.html`; recordings
are under its `recordings` directory. The mobile recording uses emulated
touch, not a physical iPhone. API responses and delivery receipts are
simulated. No production acquisition, rendering or deployment was performed.

Browser tests cover gesture cancellation, committed trim serialization,
keyboard and touch input, viewport containment, same-element playback
scrubbing, and rejection of mismatched audio evidence. Physical-device and
owner visual acceptance remain open.

## PR 51: authoritative Assets migration

Status: implementation in progress; visual and physical acceptance remain open.

The parallel workspace now presents a shared asset model and photographic tiles
in spatial rails or a paged grid. Contextual discovery, the composition source
drawer, Library and Projects use the same presentation and existing authenticated
catalog contracts. Library retains its existing organization tools. The player
moves the existing media element between the tile and expanded view; changing
presentation preserves an active element when its asset is in the new window,
or keeps it in a compact player until it can be restored. Selection is keyed
by exact source revision and interval. Legacy routes remain available.

Search uses the existing text/semantic and visual endpoints separately. Timed
speech and sampled evidence are distinguished from untimed metadata. A saved
production uses constituent artwork and can play an independently verified
existing render. A valid saved timeline also plays its exact source intervals
sequentially through the shared video surface, without rendering the composition.
Browsing never submits a render or authorizes source acquisition. Stale or
unavailable sources stop playback explicitly. No poster sequence is presented
as continuous video.

The available catalog contracts bound saved compositions to 50, kept
intervals to 200 and search results to 50; the UI cannot enumerate beyond
those server responses. Search pages window the returned results locally.
Related discovery is contextual. Recent playback is session-local; thematic rails
derive from kept review topics and saved contextual evidence groups. These groups
are not Photos albums: album membership is not exposed by the existing catalog
contract. Existing organization and native review routes remain available.

Thematic rails also include saved productions whose exact source revisions match
the topic's reviewed footage. Single and multi-source tiles share the same
geometry. Two sources use a split photograph; three or more use a hero with up
to three supporting frames sampled in source order. Clip counts describe the
timeline, and artwork loads through the existing bounded poster queue.
Resting tiles contain artwork, title and concise metadata; the artwork is the
keyboard accessible interaction target. Playback replaces artwork within the
same fixed aspect ratio, without moving neighboring tiles or categories. Active
controls recede during playback and return on interaction. Fullscreen uses the
same media surface and decoder in the browser top layer, with the composition
filmstrip visible only there. Closing stops playback and restores the artwork
and focus without inserting or resizing catalog content.

Local interaction evidence can be regenerated with
`tests/capture_media_first_visuals.py --assets-only --fixtures DIR --output DIR
--chromium PATH`. The fixture directory must contain four matching JPEG/MP4
pairs. The script records mobile emulation and desktop interactions. It tests
unrendered playback using local source videos and simulated API responses.
The self-contained HTML gallery embeds H.264 recordings and needs no sign-in or
network access. Keep private media and generated recordings out of Git.

Dashboard SHA-256: `81f3e37bd7bb82fd1008de2cfc48811cfa803cdd3a3bb64c3cac7132bf5ba61c`.
Local Chrome 159 gallery: `.runtime/media-assets-density-verified/index.html`.
The mobile and desktop captures include the resting catalog, inline playback,
fullscreen cross-source seeking and collapse. Browser regressions compare tile
rectangles, rail bounds, subsequent category positions and scroll offsets before,
during and after playback. The gallery embeds H.264 recordings for offline
viewing. The browser suite passed 23 tests.

At simulated catalog sizes 50, 500 and 5,000, the sampled spatial view mounted
21–22 tiles and zero videos at rest; grid mounted 11 tiles. Playback uses a
single shared video while active and releases it on closing. The sampled poster
RGBA estimate was 14.7 MB, excluding browser caches and GPU allocations.
Chrome reported VideoToolbox decoding; hardware decoder allocation and physical
device behavior remain unverified. The fixture API and local videos do not
establish production playback acceptance. Generated recordings and private
media remain outside Git.
