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
| Assets | Independent query rails, bounded tiles and shared spatial playback; grid and query state are retained. | Contextual Discovery and grid browsing still expose page buttons. Search is capped where the service returns ranked matches; unavailable history and evidence remain gated. | Browse separate rails, play and dock, navigate, restore and inspect a result. |
| Library | Collection covers open scoped member views; media preview uses the shared player. | Source management opens the legacy organizer intentionally. A failed collection lookup currently disappears without explaining the failure. Album membership is not inferred. | Open a collection, preview a member, return to the shelf, choose another collection. |
| Projects | Covers and storyboards open exact revisions; independent local sessions preserve edits and revision lineage. | New timeline and precision tools remain explicit controls; source editing still depends on available exact revisions. Unsaved sessions do not survive reload. | Open a production, trim/split/reorder, switch projects, resume and save a revision. |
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
- Contextual Discovery uses viewport-driven, bounded result windows instead of
  Previous/Next. Ranked search remains capped by its existing contract. The
  Assets grid still offers explicit pagination; spatial rails are unchanged.
- Library reports failed collection queries and allows retry. The legacy source
  organizer remains available through its explicit management link.
- Portfolio ignores stale search responses when updating result status.
- Projects retains its qualified storyboard and editing layout. Save, precise
  timing and delivery are explicit actions; local sessions require a save to
  survive a reload. Publication status still depends on authoritative receipts.

The workspace capture includes a Home edit/navigation/resume journey, Library
collection and playback transitions, Projects edit/switch/restore and delivery
handoff, Portfolio search and lifecycle, and Assets rail browsing and docking.
Fixtures are offline and do not establish production media availability. The
browser suite checks the new failure and race paths alongside existing visual
gates; device and owner acceptance remain outstanding.
