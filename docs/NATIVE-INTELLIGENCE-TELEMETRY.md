# Native intelligence telemetry integration

Inspected backend source at 23fc4f4. The existing agent-scoped POST routes /api/media/agent/discovery/status and /api/media/agent/inspect are read-only operations. The latter requires exact local_identifier and revision and returns only the requesting agent's evidence. The discovery eligible_asset_count is a backend policy-scope count, not a proven agent-specific video denominator. Discovery progress must never be presented as embedding completion.

The new client uses CompanionClient and these two routes only. AgentEvidenceView is independently composable and refreshes on selection or explicit request. No background inference or media acquisition. A canceled request cannot publish its results. Missing, historical and candidate evidence are distinguished; asset identity and revision must match.

## Backend integration coordination

Existing GET /api/media/index/layers, /api/media/index/performance and /api/media/index/manifest use require_auth (operator/session or bridge token). Do not pass the native agent token to these endpoints, copy bridge credentials into the native app, or broaden agent auth. The current layer response splits L3_visual and L3_text; do not sum distinct asset counts or treat either as the union. Performance receipts report images/jobs/forward passes, not committed vectors/hour. The existing global dashboard must remain unavailable until an explicitly scoped versioned projection is agreed with the backend track.

Requested read-only projection: agent scope and observation timestamp; distinct eligible current-revision video count, per-layer distinct asset presence including separate L3 visual/text, optional verified union, committed vector counters with measured time window, stage queue/activity counts, model identity and space, bounded sampled projection with evidence IDs and revision. No original media, secrets or cross-agent records. Missing values must remain unavailable. Define whether counters include ineligible/deleted revisions. No new backend endpoint added by this PR.

## Verification

Standalone Foundation contract checks passed using Swift on Linux: valid discovery fraction, invalid counts, absent counts, historical provenance, wrong revision rejection and absent asset rejection. Run from repository root:

    swiftc agents/apple/Sources/AppleMediaAgent/Intelligence/AgentIntelligenceEvidence.swift agents/apple/Tests/IntelligenceEvidence/main.swift -o /tmp/companion-intelligence-evidence-check
    /tmp/companion-intelligence-evidence-check

Mac SwiftUI compilation, actual agent requests and navigation integration remain pending. No production credentials, live media or service restart used.
