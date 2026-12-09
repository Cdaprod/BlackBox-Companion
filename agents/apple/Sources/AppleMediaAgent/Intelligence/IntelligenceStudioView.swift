import SwiftUI

/// Read-only, separately composable view. The caller owns fetching and cancellation.
struct IntelligenceStudioView: View {
    let snapshot: IntelligenceSnapshot?
    let now: Date
    var posterEvidence: IntelligenceOverview.PosterEvidence? = nil

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Text("Intelligence Studio").font(.largeTitle.bold())
                Text("Own-agent policy-eligible videos and completed-job and admitted prepared-caption evidence. Unattached records are excluded.")
                    .foregroundStyle(.secondary)
                if let snapshot {
                    if snapshot.isStale(at: now) {
                        Label("Stale telemetry — showing last observation", systemImage: "clock.badge.exclamationmark")
                            .foregroundStyle(.orange)
                    }
                    Text(snapshot.observedAt.formatted(date: .abbreviated, time: .standard))
                        .font(.caption).foregroundStyle(.secondary)
                    HStack(alignment: .top, spacing: 12) {
                        metric("Eligible videos", snapshot.eligibleVideos.flatMap { $0 >= 0 ? $0.formatted() : nil } ?? "Unavailable")
                        metric("Committed vectors / hour", snapshot.committedVectorsPerHour.flatMap {
                            $0.isFinite && $0 >= 0 ? $0.formatted(.number.precision(.fractionLength(0))) : nil
                        } ?? "Unavailable")
                    }
                    if let poster = posterEvidence {
                        GroupBox("Cached poster discovery · separate from L0–L3") {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Text("Videos with poster vectors")
                                    Spacer()
                                    Text("\(poster.present.formatted()) / \(poster.eligible.formatted())").monospacedDigit()
                                }
                                if poster.eligible > 0 {
                                    ProgressView(value: Double(poster.present) / Double(poster.eligible))
                                }
                                LabeledContent("Active poster vectors", value: poster.vectors.formatted())
                                LabeledContent("Active vectors committed in last hour", value: poster.committedLastHour.formatted())
                                Text("Poster similarity only. No source timestamp, video caption, motion or interval coverage.")
                                    .font(.caption).foregroundStyle(.secondary)
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    GroupBox("Embedding coverage") {
                        VStack(alignment: .leading, spacing: 12) {
                            ForEach(IntelligenceSnapshot.Layer.allCases) { layer in
                                coverageRow(layer, snapshot.coverageFor(layer))
                            }
                            Text("Distinct eligible current-revision videos with evidence. L3 union requires a separate measurement; presence does not prove complete interval coverage.")
                                .font(.caption).foregroundStyle(.secondary)
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }
                    GroupBox("Reported job states · shared queue, not throughput") {
                        VStack(alignment: .leading, spacing: 8) {
                            if snapshot.stages.isEmpty {
                                Text("No stage measurements available.").foregroundStyle(.secondary)
                            }
                            ForEach(snapshot.stages) { stage in
                                HStack {
                                    Text(stage.title)
                                    Spacer()
                                    if let active = stage.active {
                                        Text("Active: " + count(active))
                                    }
                                    if let queued = stage.queued {
                                        Text("Queued: " + count(queued))
                                    }
                                }.font(.callout)
                            }
                        }.frame(maxWidth: .infinity, alignment: .leading)
                    }
                } else {
                    ContentUnavailableView("Telemetry unavailable", systemImage: "waveform.path.ecg",
                        description: Text("No verified intelligence snapshot has been received."))
                }
            }.padding(24).frame(maxWidth: 1000, alignment: .leading)
        }
    }

    private func metric(_ title: String, _ value: String) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(.caption).foregroundStyle(.secondary)
                Text(value).font(.title2.monospacedDigit())
            }.frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func count(_ value: Int?) -> String {
        value.flatMap { $0 >= 0 ? $0.formatted() : nil } ?? "Unavailable"
    }

    private func coverageRow(_ layer: IntelligenceSnapshot.Layer, _ row: IntelligenceSnapshot.Coverage?) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(layer.rawValue).font(.headline)
                Spacer()
                if let row, let fraction = row.fraction {
                    Text("\(row.present.formatted()) / \(row.eligible.formatted())")
                    Text(fraction.formatted(.percent.precision(.fractionLength(1))))
                        .monospacedDigit()
                } else {
                    Text("Unavailable").foregroundStyle(.secondary)
                }
            }
            if let fraction = row?.fraction {
                ProgressView(value: fraction)
            }
        }
        .accessibilityElement(children: .combine)
    }
}
