# Workspace acceptance review

Protected starting point: `4f3c3355f27c33de91aef05166f13abedb17b647` (PR #51).
The application at this revision matches the `dcf74be` capture source; the
revision-bound [review package](reviews/workspaces/dcf74be/manifest.json) contains
native viewport captures and six-second interaction sheets. Keep these files and
the existing `tests/visual-baselines/` gates unchanged. A new design requires an
explicitly scoped baseline update. Browser emulation is not owner acceptance.

## Review findings and journeys

| Workspace | Qualified behavior / purpose | Remaining exposure or gap | Acceptance journey |
| --- | --- | --- | --- |
| Home | Featured production opens its saved revision; creative entry points launch contextual workflows. | Continue working lists saved productions but omits open local editing sessions. The feature is the first returned saved production, not a personalized recommendation. | Start a production, edit, navigate away, resume the exact local session from Home. |
| Assets | Independent query rails, bounded tiles and shared spatial playback; grid and query state are retained. | Grid and contextual Discovery load progressively. Search is capped where the service returns ranked matches; unavailable history and evidence remain gated. | Browse separate rails, play and dock, navigate, restore and inspect a result. |
| Library | Collection covers open scoped member views; media preview uses the shared player. | Source management opens the legacy organizer intentionally. A failed collection lookup currently disappears without explaining the failure. Album membership is not inferred. | Open a collection, preview a member, return to the shelf, choose another collection. |
| Projects | Covers and storyboards open exact revisions; independent local sessions preserve edits and revision lineage. | Same-tab recovery requires browser storage and current authorized source references. New timeline and precision tools remain explicit controls. | Open a production, trim/split/reorder, switch projects, reload, recover and explicitly save a revision. |
| Portfolio | Exhibition search, scope and contextual inspection use inventory contracts; delivery is an explicit handoff. | Inventory and receipts are not proof of publication. Search responses can race the status label; import/export remain in lifecycle tools. | Search each scope, inspect a work, open destination activity and prepare an exact saved revision. |

Review transition samples for stray legacy shells, repeated controls and geometry
changes. The previous sheets show contextual Discovery's pagination during the
Home journey; editing and delivery controls belong in their workflow, not on
resting catalog tiles. Test real pointer/keyboard paths and asynchronous failure
states separately from screenshot comparisons. Native touch, safe areas,
performance on physical devices and owner judgment remain open for all five.

## Scoped corrections

- Home now exposes open local sessions beside Continue working and resumes the
  same editor state. Recent production artwork opens the exact revision.
- Contextual Discovery and the Assets grid use viewport-driven, bounded result
  windows instead of Previous/Next. Grid windows retain query and scroll state;
  ranked search remains capped by its existing contract. Spatial rails are unchanged.
- Library reports failed collection queries and allows retry. The legacy source
  organizer remains available through its explicit management link.
- Portfolio ignores stale search responses when updating result status.
- Projects retains its qualified storyboard and editing layout. Same-tab recovery
  journals source references, edit bounds, order, selection, playhead, zoom and
  name in session storage. Recovery is explicit and rechecks the saved revision,
  clip identities and current authorized source revisions before opening. It does
  not save a composition or acquire media. Logout clears the journal. Undo history
  is not persisted; storage may be unavailable or cleared when the tab closes.
  Save, precise timing and delivery remain explicit actions. Publication status
  still depends on authoritative receipts.

The workspace capture includes a Home edit/navigation/resume journey, Library
collection and playback transitions, Projects edit/switch/restore and delivery
handoff, Portfolio search and lifecycle, and Assets rail browsing and docking.
Fixtures are offline and do not establish production media availability. The
browser suite checks the new failure and race paths alongside existing visual
gates; device and owner acceptance remain outstanding.

## Reload and grid qualification · bf96e3e

[Review manifest](reviews/workspaces/bf96e3e/manifest.json) records the exact
capture revision, offline fixture, viewport and scene. Affected journeys:

| Journey | Mobile | Desktop |
| --- | --- | --- |
| Assets progressive grid | [Animated](reviews/workspaces/bf96e3e/assets/mobile-animated.gif) | [Animated](reviews/workspaces/bf96e3e/assets/desktop-animated.gif) |
| Projects reload recovery | [Animated](reviews/workspaces/bf96e3e/projects/mobile-animated.gif) | [Animated](reviews/workspaces/bf96e3e/projects/desktop-animated.gif) |

Chromium regression: 53 passed, 4 skipped (capture-only cases); protected visual
gates passed without baseline changes. The separate capture run passed for both
viewports. Recovery revalidates references on request; it does not restore undo
history or make a server save. Browser emulation and offline fixtures do not
establish physical-device performance or owner acceptance.

## Physical Safari hydration investigation · 2026-12-22

The nine supplied frames show selective failures, not a blank application:
1–2 show the failed inventory request; 3–5 show missing recording,
compilation and interval artwork; 6 shows duplicate navigation; 7–8 show
working legacy discovery and source browsing; 9 shows a stalled return to
Assets. These observations are from the owner's recording. Private frames
are not redistributed in the repository.

The running dashboard and bridge both identify as
`c079d36379c2dea9540fcd9432eb90dd3283683a`, not the previous PR
head `f7d0539563c3a4c0eeb3ea38ab73e99c6910cd8e`. The dashboard file
SHA-256 is `03d08c19093a5a69f45b766a877da5a6e006a254c62088ba248c6ad5f6c29fdd`;
the served grid script matches the bridge file
`dbc1a672c410c3fe4ae38686119be835f5c8ce8eedeba8fef3c7bdb8ff21584e`.
These are runtime observations, not a deployment of this correction.

Authenticated read-only probes against the running bridge reproduced
`GET /api/inventory?collection=` returning 422 (literal validation).
The library index returned 17,146 references at inspection time. The same
six source revisions returned five ready posters and one blocked response
through both the legacy and asset thumbnail paths. A 24-ID card-context
request returned 422; the contract permits 16 IDs. The new workspace had
sent larger pages as one request. The bridge health response does not
report a Git revision; image labels and file digests supplied provenance.

The workspace now batches context requests at 16, browses the existing
library index for unfiltered recordings, omits invalid inventory collection
values, and restores the previous primary workspace after visiting a legacy
manager. The settings menu retains explicitly labeled legacy management
routes. Artwork decoding falls back to an image element when bitmap decoding
fails. Home features a production only after an explicit local choice.
The three saved revisions have no creator provenance in the composition
response; their authorship remains unverified. They were not deleted.

An isolated Chromium session served the candidate HTML against the authenticated
running bridge through a loopback proxy. Only GET and the bounded poster atlas
request were allowed. No originals, renders or publication were requested.
After a 3.5 second observation window, Home, Assets, Library, Projects and
Portfolio contained respectively 5, 17, 8, 10 and 20 visible image elements
(counts include shared player artwork, not unique source coverage).
Assets returned populated rails; Library showed three collection covers.
The first navigation run exposed a scroll offset change; after the restoration
correction, a separate run returned to 600 px at 1, 5 and 15 seconds after
visiting legacy tools. The latter run made 72 API requests with no 422s.
The earlier full navigation run recorded 58 requests, 26 repeated URLs,
no 422s or server errors, and approximately 13 MiB of Chromium JS heap.
These are browser observations, not a physical Safari benchmark; not every
poster is available and repeated requests remain.

Bridge diagnostics gap for the service owner: authenticated
`GET /api/health` currently returns `ok`, `ftp_configured`,
`ai_configured`, `provider` and `max_upload_bytes`, with no build
revision. Expose the immutable image revision through the existing health
contract in a separately qualified backend release. The browser diagnostics
currently reports this absence rather than guessing a revision.

### Device acceptance

After a qualified release, open Workspace diagnostics from the gear and
compare the served HTML and grid hashes with the release files. Check image
revision labels separately on the host; the bridge does not yet expose them
in health. On Safari, compare the same source in Source library manager
and Assets, then check compilation covers, kept intervals, Projects
storyboards, cold and warm navigation, and return to the same scroll position.
Confirm header and navigation stay stationary while workspace content scrolls.
No original acquisition or publication is required. Owner and physical
device acceptance remain pending.

### Home viewport contract

Home reserves the available workspace height between the application header and
navigation. One page title precedes the featured cover, compact creative actions,
secondary links and a horizontal Recent footage strip. The cover uses the explicitly
featured production or an available source recording; no production is promoted
implicitly. Kept intervals and All projects use smaller labels than the action
cards. Short viewports reduce secondary text and cover size. Other workspaces
retain their own scroll behavior. The new
Home-only visual references are in `tests/visual-baselines/vis-13*`; existing
protected references are unchanged. Browser viewport checks cover portrait,
landscape and desktop. Physical Safari and owner acceptance remain pending.

The protected Assets screenshot comparisons also fail on the unchanged
`f7d0539` source with the current browser fixtures (19,723 synthetic and
24,303 photographic pixels on mobile). These references were not regenerated.
They require separate visual reconciliation; a passing Home capture does not
establish acceptance of the protected surfaces.

## Responsive composition and hydration · 2026-12-22

Home now allocates a desktop feature and adjacent actions in a two-column grid;
mobile uses fluid cover height, compact actions and a horizontal recent strip.
Short landscape viewports use a smaller cover. Assets retains its independent
rails and scroll owner, Library uses collection covers, Projects uses sequence
rows, and Portfolio uses an exhibition grid. The shared menu and browse mode
symbols use accessible SVGs. The new scoped primary-workspace references live in
`tests/visual-baselines/vis-14*`; earlier and contextual references remain intact.

Workspace reads share URL-keyed, bounded in-flight requests and a session cache.
Card context is fetched in batches of at most 16 without blocking source rows;
only matching revisions receive the optional descriptions. Independent rail and
collection failures do not block other content. Recent stale reads are
revalidated on foreground/reconnect without replacing the editor or player.
The cache is cleared on logout and after saves. Artwork continues to use the
existing authenticated atlas and poster resolver; no original acquisition is
requested. Cached results are rechecked on later activation, not pushed into an
already mounted workspace. Retry remains available for failed queries.

Live qualification used an isolated browser and a loopback allowlist proxy to
the running authenticated bridge, with read-only GET and bounded atlas requests.
The local shell simulated operator entry; this does not qualify device login.
At 390×844 and 1440×900, initial Home artwork appeared at approximately 5.2s
and 4.9s respectively. Cold workspace text appeared in 63–374ms in this run;
warm activation was 42–205ms. Assets showed four to six populated rails during
the observation windows. The full navigation runs made 82 and 76 requests,
including 38 and 36 repeated URLs respectively. Repeats include artwork and
legacy initialization; these are not all duplicate in-flight requests. No page
errors were observed. A proxy-blocked legacy narratives request returned 403;
this was not a bridge authorization result. No private artwork is included here.
Physical Safari, touch performance and owner acceptance remain pending.

The protected contextual snapshot gate still fails for Discovery on both the
unchanged `9eee7c6` checkout and this candidate. A separate comparison also
found existing Review, Composition and Delivery baseline mismatches on that
starting revision. These old baselines were not rewritten. The primary workspace
references are a scoped visual change; contextual baselines require independent
reconciliation before the full visual gate can be considered green.
Comparing fresh captures of `9eee7c6` and this candidate after scoping the
toolbar showed zero changed pixels for Review, Composition and Delivery at
both sizes with both fixtures; Discovery differed by at most 0.04% of pixels
at a per-channel threshold of 24. This does not replace the protected gates.


## Product audit: Library shelf recovery · d826d03 follow-up

The five workspace views were inspected in Chromium at 390 × 844 and
1440 × 900 using the existing offline photographic fixtures. The responsive
matrix also exercised 320 × 568, 844 × 390, 768 × 1024 and 1920 × 1080.
Home presents creative actions and recent footage; Assets retains independent
rails and shared playback; Projects exposes saved revisions and the editor;
Portfolio shows scoped inventory and destination activity. These observations
do not establish live source availability or device acceptance.

The Library shelf had a concrete gap: a failed Kept intervals or Media index
lookup removed its card silently, indistinguishable from an empty collection.
Each card now retains its entry, reports a failure with an independent retry,
and distinguishes an empty result. Opening an empty collection explains the
empty state. Successful collections and the existing evidence collection retry
remain independent. No media acquisition or writes are triggered.

Qualification: the new browser regression covers both cards at mobile and
desktop sizes, including failure, retry, empty result and navigation. It failed
before the change and passed afterward. The existing six-size workspace matrix
passed on the starting revision. Protected visual baselines were not rewritten.
Physical Mac/iPhone acceptance, live authenticated data and native parity
remain open under #29 and #59. #52–58 retain their existing acceptance gates.



## Progressive artwork and discovery

The workspace menu no longer advertises the legacy asset tools page. The
source library manager and other administrative destinations remain available.
Artwork is revealed only after the image decodes, with a short fade that
respects reduced-motion preferences. Existing bounded poster requests and
retries remain in use. Discovery can reorder ranked rails after supplementary
evidence arrives, preserving the scroll anchor and deferring moves while a
player or focused control is active. This changes presentation, not ranking
scores or media permissions.

The browser regression uses offline photographic fixtures at mobile and
desktop sizes with both motion preferences. Live PhotoKit coverage remains
unverified: the documented Companion web origin did not finish loading in the
available browser session. No claim is made that every source has artwork.


## Artwork loading and recovery · 2026-12-30

The integrated workspace candidate shows a restrained pending surface while
poster requests are queued or claimed. Decoded artwork replaces it in place.
Reduced-motion mode uses a static surface. A failed secondary mosaic tile
cannot overwrite the ready state of another tile; the card exposes its
aggregate busy state to assistive technology. Existing bounded requests and
retry limits remain in force.

Chromium exercised delayed artwork and stable geometry at 390 × 844 and
1440 × 900 with both motion preferences. The workspace regression completed
with 37 passed and 2 skipped; the six-size visual gate passed 6 tests.
Screenshots produced by the new browser cases use offline photographs.
Live library coverage, actual device rendering, native parity and owner
acceptance remain open under #29 and #59. No baseline was refreshed.

## Portfolio lifecycle recovery · 2026-12-30

Saved drafts, local destination receipts and provider status now load
independently. A failed section offers its own retry without blocking the
others. Closing the panel invalidates outstanding responses. Publication
remains separately authorized.

Workspace regression: 38 passed, 2 skipped. A browser fixture holds the
provider response while verifying drafts and receipt retry remain usable.

## Home intent and recovery · 2026-12-30

Home's production and stock actions open the shared Assets workspace with
an explicit intent and an exit control. Stock review continues to require an
independent interval and separate rights review. Home and Projects share
the local recovery shelf; recovery checks current references on request,
offers retry after failure and never saves a production implicitly.

Workspace regression: 43 passed, 2 skipped. Mobile and desktop browser
fixtures cover intent, review, exit, reload recovery and retry. Six protected
visual checks passed without updating baselines. Live PhotoKit, physical
