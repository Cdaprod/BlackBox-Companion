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
