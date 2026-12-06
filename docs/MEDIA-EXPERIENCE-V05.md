# V05 — Shared immersive media surfaces and real-vector scenes

The same reusable full-card source viewer now underpins Assets, semantic search matches, narrative candidates, suggested intervals, related recordings, and captured Portfolio records. All retain their distinct titles, contexts, provenance, and actions.

## Interaction contract

- Source imagery occupies the whole card as the hero layer, with a gradient inspector over its lower portion.
- Hover on desktop or touch-and-hold previews a sequence of actual indexed frames where at least two exist. The sequence is **sampled observations**, not continuous video.
- Release, pointer leave, visibility loss, or leaving the viewport stops active motion and restores the selected poster.
- Tap or the expand control opens a full-frame inspector, uncropped and keyboard-dismissable.
- Source frame selection changes the actual poster frame.
- The lower metadata inspector is capped at 52–55% of card height, scrollable and accessible.
- Concept chips search existing index data, and captured portfolio tags search captured metadata; no inference or publishing is launched by clicking tags.

A real video element is present but accepts only a verified same-origin authorized media-stream URL. No native Photos-to-web streaming endpoint is commissioned yet, so continuous video playback is not currently available in the browser.

## Real embedding spaces in Blender

The production database has 7,244 current L3 vectors with 256 dimensions and nine L3 vectors with 384 dimensions. There are also three L0 vectors of 384 dimensions not included in this scene. The read-only exporter produces a deterministic 1,600-point 3D projection with the source embedding space preserved in each record. **Distances across 256D and 384D spaces are not comparable.**

- tools/blender/export_semantic_points.py produces docs/showcase/semantic-space-points.json without writing to the database.
- tools/blender/render_semantic_svg.py produces docs/showcase/semantic-space-preview.svg directly from those coordinates.
- tools/blender/render_semantic_space.py can create a .blend scene with instanced points, labels, and a moving camera, then optionally render an MP4 in an authorized Blender installation.
- Positions derive from real vectors through seeded orthonormal Gaussian axes. This is not PCA or UMAP.
- Exported coordinates exclude raw embeddings, source locators, original captions, private identifiers and video bytes.

The Blender scene generator and source-derived SVG are implemented. **A .blend file and MP4 have not been rendered** because this session has no connected Blender MCP action or allowlisted Blender executable.

## Verification and release criteria

- Full browser checks at 320, 375, 390, 430, 768 and 1440 pixels, with no page-level horizontal overflow.
- Correct source-available/pending/stale state; no synthetic thumbnails.
- Long-press, hover, frame selection, play stop and full-frame inspector pass contract checks.
- Regression suites and read-only projection fixture pass.
- No semantic database reset, Photos access, inference rerun, media publish or permission change.
