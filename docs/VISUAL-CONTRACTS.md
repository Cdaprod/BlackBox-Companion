# Visual contracts

VIS-01 baseline: `d419abaa5a6b0567b95d3f7934e61dc1fae34323` (PR #51).
The protected reference images live in `tests/visual-baselines/vis-01/`.
They cover Home, Assets, Library, Projects, Portfolio, Discovery, inline
preview, Review, Composition and Delivery at 390×844 and 1440×900.
The fixture uses local generated video, mocked authenticated responses and
Chromium with reduced motion. Playback is paused at the first frame for
repeatable snapshots. These are browser contracts, not physical device approval.

Run `python -m pytest tests/test_visual_contracts.py` with Playwright Chromium,
Pillow and ffmpeg installed. The test compares each viewport against the
checked-in image, allowing fewer than 0.5% of pixels to differ by more than
24 RGB levels. Use the same Chromium and fonts as the baseline environment;
investigate platform differences rather than replacing images to make a test pass.
The normal test never updates references. `VIS_BASELINE_CAPTURE=1` writes all
references and is only for an explicitly authorized baseline change. Review
the image diff and commit the authorized delta separately. Protected pages
must not be recaptured to hide regressions.

## Component boundaries

The five primary destinations remain Home, Assets, Library, Projects and
Portfolio. Discovery, Review, Composition and Delivery are contextual stages.
The media workspace uses the existing tokens, responsive shell and editor.
Changes to the Assets poster and player are scoped to catalog tiles; the
remaining surfaces retain their existing geometry and behavior. Browser
fixtures exercise the real presentation with synthetic media and never access
Photos, acquisition, rendering or production services.

## VIS-02 through VIS-08: catalog spatial player

The intentional Assets change is recorded in `vis-02/{mobile,desktop}/assets.png`.
The VIS-01 images remain unchanged. All other snapshots still compare against
VIS-01. The Assets tile has a fixed 16:9 slot: title, type, duration and evidence
are artwork overlays. Compilation artwork samples at most four constituent
posters; this is an artwork budget, not a timeline or eligibility limit.

Activation uses the existing media surface and playback controller. Expansion
uses the same card in the browser top layer, with a separate backdrop and a
rectangle-based animation. Docking keeps that element alive; restoring or
closing does not request a new stream. The original slot stays in flow and
retains its artwork. If its slot is offscreen, returning docks the player.
Closing releases playback. Browsers without Popover support retain the existing
fullscreen fallback. Reduced motion skips the animation. Only Assets catalog
tiles use this presentation; other workflows retain their own layouts.

`test_spatial_player_geometry_and_ownership` checks the slot, rail, next category,
scroll offsets and video identity during expansion, docking, restoration and
dismissal at both viewports. `test_mixed_artwork_geometry_is_invariant_during_preview`
also exercises a 256-clip fixture. Existing sequence tests cover seeking and
source transitions. These tests use local video and mocked authorization;
they do not establish physical-device acceptance or production media access.

To capture review artifacts without changing references:

```sh
VIS_CAPTURE_OUTPUT=/path/to/comparisons python -m pytest tests/test_visual_contracts.py::test_protected_surfaces
VIS_RECORD_DIR=/path/to/recordings python -m pytest tests/test_visual_contracts.py::test_spatial_player_geometry_and_ownership
```

Playwright writes recordings when each browser context closes. Review them at
the corresponding viewport sizes. Physical touch, hardware decoder memory and
real media continuity still require device and authorized runtime qualification.

## VIS refinement: protected surfaces and artwork

The populated before-change captures in `tests/visual-baselines/vis-03/`
record the presentation at `21850d9` using the fixture harness committed in
`8331de8`. They cover Home, Assets, Library, Projects, Portfolio, Discovery,
Review, Composition and Delivery at 390×844 and 1440×900. The Portfolio
inventory capture also exercises its populated state. The unchanged surfaces
continue to compare to these images. The authorized Assets delta compares to
`vis-04/{mobile,desktop}/assets.png` (synthetic playback fixture) and
`assets-photo.png` (photographic fixture). Earlier baselines remain intact.

The owner contact sheet attached to PR comment 7919998305 matches the
SHA-256 of `docs/ux/media-first-mobile-review.png`:
`a311c484ec58832fece557500ddbad931e3924b3771634821449f18b7a86a775`.
That file originated in `8310057` and shows an early workflow navigation
scheme. It is historical evidence, not the current navigation contract.
Home, Assets, Library, Projects and Portfolio are the primary destinations;
Discovery, Review, Composition and Delivery are contextual. Portfolio currently
opens the existing legacy presentation, which still has a distinct visual
theme and navigation. Its captured appearance is a regression baseline, not
evidence of visual parity or owner acceptance.

Assets alone use title, duration and a compact type/count glyph over artwork.
Retrieval and source evidence are available from the active player's Media
actions → Inspect source evidence. Expanded playback uses the existing top
layer and backdrop; docking caps width at 192px on mobile and 224px on desktop,
positioned above fixed navigation and safe areas. Presentation changes retain
the active media element and do not change catalog slots.

Photographic fixtures in `tests/fixtures/vis-photography/` are cropped to
640×360 JPEGs from the locally installed scikit-image sample data: coffee
(Rachel Michetti, CC0), Chelsea (Stefan van der Walt, CC0), camera (Lav
Varshney, CC0), astronaut (NASA, public domain), rocket (SpaceX, public
domain). These are test posters only. The fixture video is locally generated;
neither the images nor mocked responses establish production media access.

Run `python -m pytest tests/test_visual_contracts.py tests/test_media_first_browser.py`
to compare protected surfaces and exercise playback. `VIS_CAPTURE_OUTPUT` also
exports populated captures; `VIS_RECORD_DIR` records spatial interactions as
described above. Captures do not grant physical device or owner acceptance.

## VIS-09 / VIS-10 — continuity and future presentation migration

The primary navigation is Home, Assets, Library, Projects and Portfolio.
Discovery, Review, Composition and Delivery are contextual workflows. Navigation
alone must not select a source, change a composition, or start an acquisition.

A docked player is application owned. It may move between routes while retaining
the same media element, authorization and logical playback session. Restoring
returns to the originating asset when present; otherwise the player remains
docked until it can be restored or expanded. Only an explicit Review interval
or Add to project action transfers a source session into the corresponding
workflow. Composition still requires the existing explicit sequence actions.
Signing out or losing the operator session closes playback.

**VIS-10:** Portfolio now uses the workspace shell and photographic grid.
The cumulative pre-VIS-10 visual reference remains commit `7b7fd75`.
The existing inventory controls, search, collection selection, pagination,
export, import and earnings remain backed by the original contracts. Only
Portfolio receives new visual checks; all prior baselines remain available.
The primary tabs remain Home, Assets, Library, Projects and Portfolio.
Portfolio checks use low resolution color features in
`tests/portfolio-visual-signatures.json` plus browser interaction assertions.
These detect broad visual changes; inspect native captures for fine detail.
The local reference captures were reviewed, but are not committed because the
source review tool does not inspect binary files.

The Assets photographic surface is the intended shared presentation language
for future Home, Library, Projects and Discovery refinement. Adoption requires
separately authorized, scoped visual changes. Preserve their existing positions,
sizes, grid density, navigation and functional responsibilities until then.

### Current review evidence

Generate a new current-state package from a clean committed checkout with
`python tests/package_visual_review.py --output /absolute/local/review-directory`.
The manifest records the full commit, HTML blob, fixture, route, state, viewport
and image hashes. Native viewport images and labeled PNG sheets contain current
populated offline captures only. Protected baselines remain in
`tests/visual-baselines`; they are never substituted for current screenshots.
The fixture uses local photographs and mocked authenticated API responses, not
production media. Portfolio captures show the migrated shell. Delivery shows
source artwork, not a validated rendered output.

Use `--demos` to add separately labeled mobile and desktop GIFs, chronological
PNG storyboards and native screenshot frames for the nine VIS-09 interactions.
The playback fixtures are locally generated from the repository photographs;
the deterministic test-pattern fixture remains separate. GIF timing is sampled
for review and does not establish physical device or production acceptance.

### Animated review contacts

Run `python tests/package_visual_review.py --output /absolute/review --demos`
from a clean committed checkout. Chromium compositor captures are timestamped
and sampled on a shared 20 fps clock. Each of the nine labeled viewports starts
at zero and holds its final frame until the full sheet loops. The mobile and
desktop GIF contacts accompany individual GIFs, static storyboards, native frames
and a commit/route/fixture manifest. No production media is accessed. The
backdrop and expansion views intentionally share the same interaction capture.
Contact sheets use a shared palette and changed-region encoding to reduce
mobile transfer size while retaining the sampled clock.

### Issue-driven qualification

Issue #53: Home's Explore library opens the curated Library projection.
Continue working opens the exact saved revision in the Projects editor;
delivery requires a separate action. Navigation performs no editorial writes.
Owner and physical-device acceptance remain open.

VIS-09 regression: a detached dock tile previously retained its catalog title
at the session plane's zero-size origin, leaking text over Library. Hide
catalog-only descendants and origin artwork on the detached plane; the
popover player remains visible and owns the same video element.
# Issue #54: Assets browsing restoration

Spatial browsing remembers the first visible rail by stable identity and viewport
offset as well as its independently bounded horizontal window. On return, the
target rail is loaded before restoring its position; if unavailable, the
workspace falls back to the saved document offset. This does not change catalog
geometry, retrieval eligibility or playback ownership.

## Issue #55: Library reference views

Library's existing inventory grid remains available. Organize library opens
Kept intervals, All media and the existing inventory manager. Kept intervals
resolve saved source revisions through the shared asset grid; stale references
are excluded. The chosen view and search survive primary navigation.
Review remains the explicit place to keep a new interval. Native albums,
durable bookmarks and membership editing remain dependent on #50; kept
intervals are not represented as favorites or native albums.

## Issue #56: Saved project timeline handoff

Open production recalls the exact saved revision. Edit in timeline explicitly
resolves its current source selections and loads their ordered intervals into
the existing editor. It refuses stale references or an occupied timeline.
Navigation performs no save. An explicit save uses the composition ID and
expected revision, retaining output and audio settings; authored captions
require timing confirmation. Close revision discards local edits only after
confirmation. Delivery remains a separate action.

## Issue #57: Portfolio lifecycle

The Portfolio workspace retains submitted and workspace inventory. Its optional
local lifecycle view reads saved drafts, destination receipts and provider
connection state. A local validation or response is not proof of publication.
Opening a draft or preparing delivery is explicit; browsing performs no writes.

## Issue #58: Shared playback arbitration

The docked player keeps its element across primary navigation. Review and
Composition take ownership only through explicit actions. A new preview
replaces the previous docked session; navigation alone does not select or
save editorial material. The detached session plane must hide catalog text.
Browser checks cover same-element transfer, replacement and spatial geometry.

## Issue #59: Qualification boundaries

Run the browser, protected visual and VIS interaction suites together, then
package the clean revision with `--demos`. Review the manifest, populated
captures and synchronized contacts. Include the distinct multidirectional
Assets demonstration. Do not rewrite protected baselines to pass a check.
Browser emulation and local photographic fixtures do not establish physical
Mac/iPhone acceptance or production media availability. Keep the draft open
until the owner completes those checks.
## Per-workspace review and independent editing sessions

Home resumes work and starts creative workflows. Assets is the reference for
spatial discovery and media playback. Library organizes and inspects curated
references. Projects manages productions and is the home of the direct
manipulation editor. Portfolio presents inventory, submissions and delivery
handoff. Shared artwork and transport do not imply identical layouts.

Projects retains each open editor in the current browser session when navigating
away. Resume restores the same timeline, selection, playhead, zoom and local
undo state. Opening another production creates an independent workspace using
the existing source and revision references. Navigation does not save or
select material. Explicit saves use the existing composition contract and
optimistic revision check. Unsaved sessions are not durable across page reloads;
save explicitly to recover a revision later. Revisions of the same production
can be opened independently. History follows exact parent references on demand;
saving an earlier revision as an update is subject to the current-head check.
Save as new uses a distinct name and the existing source references. See
[the composition contract](CONTENT-ADDRESSED-COMPOSITIONS.md).

### Individual issue review packages

From a clean committed checkout run:

    python tests/package_workspace_reviews.py --output /absolute/empty/review

The package captures populated offline photographic fixtures in Chromium at
390×844 and 1440×900. Each tab receives separate static and animated sheets,
native viewport PNGs, and a manifest with the source commit and file hashes.
Animations use actual compositor frames on a shared 20 Hz clock and hold the
last frame. Review loops last six seconds: a 0.5 second lead, 4.5 seconds of
recorded motion and a one second final hold. The capture directory retains
the original recordings. These are
browser-emulated reviews, not physical-device or production acceptance.
Embed review images at about 300px or 48% width, linking to the full file.


## Contextual interaction and progressive disclosure

The media, timeline, collection and production are the interaction surfaces.
Use direct manipulation where it conveys the operation: scrub the viewer,
trim clip edges, reorder clips, and inspect or act on the selected object.
Keep precise keyboard and numeric alternatives available on demand. Place
secondary actions beside their subject; avoid detached administrative forms,
redundant navigation and global menus in focused editing workflows.

Each workspace retains its purpose: Home starts or resumes intent, Assets
discovers and plays, Library curates references, Projects edits and manages
revisions, and Portfolio tracks commercial lifecycle. Reuse interaction
primitives without copying page layouts. Navigation does not select, save,
render or publish. Explicit save and delivery handoff bind exact revisions.
Use the existing media playback owner and preserve catalog geometry.

The legacy interfaces remain available for compatibility. A scoped migration
must qualify the actual path and its intermediate frames on mobile and desktop;
protected visual baselines must not be regenerated to hide unrelated changes.

## Workspace information architecture (issues 52–57)

The shared tokens, navigation and media player do not define page composition.
Each workspace has its own hierarchy:

| Workspace | Hierarchy and visual grammar | Objects and interactions |
| --- | --- | --- |
| Home | Asymmetric editorial launchpad; featured resume beside creative entry points | Resume an existing production or explicitly start a workflow |
| Assets | Compact independent photographic discovery rails | Query, browse, preview and inspect authoritative media |
| Library | Collection shelf with layered photographic covers; collection detail inside the workspace | Open curated references and kept intervals; organize through existing library tools |
| Projects | Production rows with a cover, ordered storyboard and revision context | Resume independent editorial sessions or open an exact revision; edit on the timeline |
| Portfolio | Exhibition with a featured work and subordinate finished-work gallery | Inspect destination status, receipts and explicit delivery handoffs |

Collection membership and commercial status require authoritative evidence.
Project and portfolio browsing advances automatically in bounded windows; the
retrieval mechanism must not imply publication or alter editorial selection.
The CAS and revision contract remains [the composition specification](CONTENT-ADDRESSED-COMPOSITIONS.md).

### Direct workspace interactions

- Home: select the featured artwork or title to resume its exact production;
  preview is contextual and does not select an editorial revision.
- Library: select a layered collection cover to browse its members in the
  collection workspace; return to the shelf to choose another collection.
- Projects: select the production cover, title or storyboard to open its exact
  revision. Show revision lineage and sequence duration beside the storyboard.
  Open editing sessions remain independently resumable.
- Portfolio: search inline and choose a named scope. Inspect a work in context
  for its record details; publication receipts and destination tools remain in
  the publication lifecycle disclosure. Inspection never publishes.

The workspace review fixtures use distinct collection membership, production
revisions and commercial records. They are offline examples, not evidence of
production availability or owner acceptance.

## VIS-15: intrinsic sizing and responsive composition

Home preserves a 16:9 feature surface, using a 4:3 editorial crop on tall phones and portrait tablets. At 900px of workspace width, the
feature and creative action tiles share a row; below that they stack. Short landscape screens place actions and recent footage beside the feature. Action
tiles retain icons and at least 76px height (52px in the side column). Recent
posters use a 150px minimum, 44cqw preferred and 300px maximum; wider layouts
use 180px / 20cqw / 340px. Home may scroll vertically when the available height
cannot accommodate these dimensions. Landscape never compresses the image to
fit the shell. The horizontal recent rail remains independently scrollable.

Assets rails use 160px / 25vw / 320px poster widths and 16:9 artwork.
Library covers use 142px / 23vw / 290px tracks and a 1.55 cover ratio.
Projects use a 100px / 28% / 340px cover column, 16:9 artwork and a
36px / 6dvh / 80px sequence strip. Portfolio tracks use 160px / 23vw /
310px, with a featured span on wider screens. These are minimum / preferred /
maximum values; narrow containers may use their full available width.

The browser matrix checks actual media bounds, aspect ratios, action target
sizes and visible icon geometry at six viewport sizes. Native scrolling is
the fallback for short viewports. The VIS-15 Home and Assets references
record the authorized sizing delta; earlier references remain in place.
Review now hides the Discovery toolbar while retaining it for restoration. Contextual references are separately versioned in vis-15-context and
vis-15-context-photo to reconcile the previously failing contextual captures.
Capture flags are restricted to these named surfaces; normal runs never write
references. Review the contextual deltas before accepting a future change.

### Live retrieval audit

Read-only authenticated bridge search, four configured queries, 50 raw hits
each: workshop 30 unique source revisions (20 repeats), nature 39 (11),
engineering 36 (14), speech 34 (16). The existing rail normalization keeps
one result per exact source revision. Semantic rails now defer repeated cover
sources behind distinct covers, retaining all eligible compilations and their
revision identities. A bounded sample of eight distinct
sources per query returned eight available thumbnails and zero byte-identical
artwork pairs in each sample. This does not rule out visually similar scenes
or duplicates outside that sample. The offline multidirectional fixture had
reused two photos repeatedly; it now uses five before repeating. No originals
were acquired and no backend ranking contract changed.
