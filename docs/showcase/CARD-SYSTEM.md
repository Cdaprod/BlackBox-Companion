# Media interface catalog

Companion uses a shared immersive media surface, not an unrelated visual design for every workflow. This is a source-level inventory, not a claim that every mode has been visually commissioned with owner footage.

## Shared card variants

| Variant | Context | Renderer / interface |
| --- | --- | --- |
| Full-source video | Source duration, poster, semantic context | `mediaAssetCard` |
| Still image | Source geometry and image context | `mediaAssetCard` |
| Suggested interval | Selection bounds, story timeline, evidence | `loadIntervalSuggestions`, `makeStoryTimeline` |
| Semantic result | Matched observation, provenance, source selection | `semanticMatchCard` |
| Narrative | Speech excerpt and narrative evidence | `loadNarratives` |
| Portfolio | Captured submitted footage and metadata | `portfolioMediaCard` |

All use or extend the shared `attachImmersiveMedia` surface. Related recordings and durable discovery plans group/reuse source cards; they are not another independent card renderer. Do not count mobile/desktop layout, portrait/landscape, or playback/fallback states as separate card components.

## Distinct presentation shells

| Shell | What to show |
| --- | --- |
| Immersive card gallery | Populated cards, semantic overlays, gradient and timeline |
| Expanded source inspector | Uncropped source, preview/playback distinction, context and keyword chips |
| Comparison dialog | Multiple selected real sources side by side |
| Relationship/discovery group | Multiple source cards with relationship evidence and actions |
| Browser library tile grid | Dense zoomable catalog, separate from the immersive gallery |
| Native library tile grid | Swift/AppKit library browsing |
| Native metadata inspector (web) | Evidence, metadata comparison and review boundaries |
| Composition review/editor | Ordered source intervals, caption track and preview |
| Preparation queue | Imported real footage and editable draft metadata |

These nine presentation families are a practical showcase taxonomy. Several include multiple states or nested components. The full 13-slot README manifest also covers workflow views, not just individual cards. A still-image example can be included in the Media Library capture without implying the video-only Assets workspace includes photos.

## Required visual coverage

- Use the same recognizable, owner-approved source across compact story card, expanded inspector, and comparison where feasible.
- Show the actual source image, readable context and time range, and correct preview quality/status. Do not conceal low-resolution or sampled-only status to imply continuous playback.
- Show desktop grid density and mobile two-column cards. Include portrait/landscape behavior and meaningful contextual overlays.
- Do not publish screenshot browser chrome, private host names, sensitive scenes or other private information. No fabricated examples, empty cards or pending placeholders.
- Captures in the manifest must pass explicit review and revision verification. The two supplied mobile references demonstrate design direction; they are not automatically approved public assets or proof of a current committed runtime.

Source anchors: [dashboard](../../blackbox-portable-dashboard.html), [browser grid](../../bridge/library_grid.js), [native grid](../../agents/apple/Sources/AppleMediaAgent/PhotoLibraryGrid.swift), [shared surface contract](../MEDIA-EXPERIENCE-V05.md).
