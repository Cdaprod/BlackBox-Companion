# Workspace visual review

Browser captures: `d2bd4da1140bacacb125e19cca1fab8970752c6b`.
Packaging: `d2bd4da1140bacacb125e19cca1fab8970752c6b`. See [manifest](manifest.json) for file hashes,
viewport dimensions, timing and native screenshots. Each tab has mobile
(390×844) and desktop (1440×900) static and animated sheets. GIFs use
recorded Chromium frames on a shared 20 Hz clock. Each loop lasts six seconds:
0.5 seconds of lead-in, 4.5 seconds of slowed recorded motion and a one-second
final hold. Encoded GIF durations were verified.

The fixtures use the repository's licensed photographic test images and
locally generated video with mocked authorized API responses. Asset search
evidence, account totals and project identities are fixture data. These
captures do not establish production media access or physical-device acceptance.

## Routes and interactions

The workspace uses application state within `media-first`, rather than
separate URL paths for each stage.

| Tab | Capture | Workspace state or transition |
| --- | --- | --- |
| Home | home-overview | Home |
| Home | creative-intent | Home → contextual Discovery |
| Home | library-entry | Home → Library |
| Home | resume-project | Home → saved production → Composition |
| Assets | spatial-browse | Discovery stage, Assets spatial catalog |
| Assets | rail-navigation | Assets horizontal and vertical browsing |
| Assets | preview-and-dock | Assets → playback → expand → dock |
| Assets | restore | Dock → restore → dismiss |
| Library | library-overview | Discovery stage, Library catalog |
| Library | curated-references | Library organization menu |
| Library | return-to-media | Close organization menu |
| Library | return-to-timeline | Library → Projects → resume Composition |
| Projects | projects-overview | Discovery stage, Projects catalog |
| Projects | open-revision | Projects → saved production → Composition |
| Projects | scrub-split-reorder-zoom | Composition ruler, split, reorder and zoom |
| Projects | trim-and-insert | Trim handle drag and source drawer insertion |
| Projects | switch-and-restore | Open another project, resume first workspace |
| Projects | prepare-delivery | Projects → saved production → Delivery |
| Portfolio | portfolio-overview | Portfolio |
| Portfolio | inventory-search | Portfolio collection search |
| Portfolio | local-lifecycle | Portfolio local production lifecycle |
| Portfolio | delivery-handoff | Portfolio → Delivery |

Open any sheet for its full resolution, or use the native viewport PNGs in
each tab directory for legible individual inspection. Unsaved editor state
is retained during navigation in the current session; save explicitly for
recovery after reload. Owner visual and physical-device acceptance remain open.

## Scoped visual delta

Projects opens exact revisions directly into the editor. The global menu is absent in focused editing; revision history and explicit branching are contextual. Mobile saved titles remain readable. No protected baseline was regenerated.
