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
