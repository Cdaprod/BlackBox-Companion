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
