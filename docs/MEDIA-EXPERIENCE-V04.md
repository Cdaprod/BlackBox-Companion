# V04 — A media-first semantic experience

## North star

Footage is the hero, semantic evidence is adjacent, and each next action is unmistakable. We are designing for an actual person's iPhone and Mac rather than shrinking a diagnostic dashboard. Every visual source image must come from the person's actual footage; never fabricate a thumbnail to fill a card.

## Native-feeling card anatomy

1. **Immersive hero:** actual source frame at its native aspect ratio, time-bound source identity, revision-aware frame status, and a cinematic gradient that never hides important pixels.
2. **Meaning at a glance:** one editorially readable context phrase, concise scene description and a few inferred concept chips. Label the chips as candidate visual concepts, not publication keywords.
3. **Tactile time:** interval start/end and actual sampled frames in a frame strip. Frame taps change the hero. No invented audio waveform, no fabricated frame times.
4. **Intentional action:** obvious primary review action; secondary preview, refine, and provenance options. A stale source blocks actions until evidence is reconciled.
5. **Progressive depth:** full context, concept provenance, rights boundaries, source metadata, and production blockers expand on demand. The technical data is available, but it does not dominate the surface.

## Responsive layout

Mobile widths 320/375/390/430: one complete full-width card, no clipped neighbors or hidden controls, touch targets at least 44px. Tablet 768: responsive two-column cards. Desktop 1440: 2–3-column media gallery, not a horizontal single-card scroll rail. No document horizontal overflow.

Visual language: deep graphite surfaces, meaningful cyan evidence signals, restrained warm highlights for creative actions, clear focus states, and subtle transforms. All motion honors reduced-motion preferences. Loading states are bounded and never spin forever.

## Truthful content contracts

- A source frame is only 'available' if actual frame bytes are present.
- 'Pending' and 'unavailable' are distinct states with recovery controls.
- Valid previously loaded content is retained for the same asset+revision.
- Visual candidate tags may drive search without publication approval.
- Neither navigation nor changing layout may launch reindexing or source reprocessing.
- Audio-analysis, publication, Photos permissions, and inference remain separate gated actions.

## Existing knowledge already recovered

Read-only verified production snapshot, December 6, 2026: 65,879 Apple Photos references; 80,379 retrieval records; 7,244 visual concept records; 2,809 assets with candidate labels; two completed deeper-understanding reports containing 15 keywords total. Frequent candidate concepts include outdoors, children, sports, dining, vehicles, food and travel. These counts describe distinct data layers, not interchangeable numbers of analyzed videos.

## Inspiration to study, not copy

- [ClipAtlas](https://github.com/xinsen854/ClipAtlas): multi-layer semantic timelines and timecode-based search.
- [kist](https://github.com/jdoscher/kist): visual asset browsing and hover scrubbing.
- [openklip](https://github.com/craftled/openklip): timecode-linked semantic moment cards.
- [Video.js thumbnail tracks](https://videojs.org/docs/framework/react/guides/thumbnails): real storyboard assets used for scrubbing.

The goal is an original, portable BlackBox Companion experience using the existing HTML architecture unless another framework demonstrably improves maintainability and performance.

## Verification

Revision-aware preview persistence across navigation; real-frame filmstrip operation; candidate-chip searches without new inference; viewport regressions; explicit no-image states; and screenshots reviewed at actual size prior to README promotion.