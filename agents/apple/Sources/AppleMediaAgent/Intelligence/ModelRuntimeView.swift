import SwiftUI

struct ModelRuntimeView: View {
    let snapshot: ModelRuntimeSnapshot?
    let now: Date
    let storedSpace: EmbeddingSpace?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Model inspector").font(.title2.bold())
                Text("Observed runtimes, not training activity.").foregroundStyle(.secondary)
                if let storedSpace, storedSpace.valid {
                    GroupBox("Selected embedding · persisted model identity") {
                        VStack(alignment: .leading, spacing: 8) {
                            LabeledContent("Model", value: storedSpace.model)
                            LabeledContent("Revision", value: storedSpace.revision)
                            LabeledContent("Dimensions", value: storedSpace.dimensions.formatted())
                            LabeledContent("Space signature", value: storedSpace.signature)
                            Text("Stored evidence does not establish whether the model is currently loaded.")
                                .font(.caption).foregroundStyle(.secondary)
                        }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                    }
                }
                if let snapshot, snapshot.valid {
                    Text("Observed " + snapshot.observedAt.formatted()).font(.caption).foregroundStyle(.secondary)
                    if snapshot.isStale(at: now) {
                        Label("Stale observation", systemImage: "clock.badge.exclamationmark").foregroundStyle(.orange)
                    }
                    if snapshot.models.isEmpty {
                        ContentUnavailableView("No model observations supplied", systemImage: "cpu")
                    }
                    ForEach(snapshot.models) { model in
                        GroupBox {
                            VStack(alignment: .leading, spacing: 10) {
                                HStack {
                                    Text(model.model).font(.headline)
                                    Spacer()
                                    Text(model.residency.rawValue.capitalized)
                                        .foregroundStyle(model.residency == .loaded ? Color.teal : Color.secondary)
                                }
                                LabeledContent("Revision", value: model.revision)
                                LabeledContent("Runtime", value: model.runtime)
                                LabeledContent("Modalities", value: model.modalities.isEmpty ? "Unavailable" : model.modalities.joined(separator: ", "))
                                LabeledContent("Embedding dimensions", value: model.space.map { $0.dimensions.formatted() } ?? "Unavailable")
                                LabeledContent("Space signature", value: model.space?.signature ?? "Unavailable")
                                Divider()
                                LabeledContent("Active requests", value: model.activeRequests.map { $0.formatted() } ?? "Unavailable")
                                LabeledContent("Last batch", value: model.lastBatchSize.map { $0.formatted() } ?? "Unavailable")
                                LabeledContent("Last inference", value: model.lastInferenceMilliseconds.map { $0.formatted(.number.precision(.fractionLength(1))) + " ms" } ?? "Unavailable")
                                LabeledContent("Resident memory", value: model.residentMemoryBytes.map { ByteCountFormatter.string(fromByteCount: $0, countStyle: .memory) } ?? "Unavailable")
                            }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                        }
                    }
                } else {
                    ContentUnavailableView("Model telemetry unavailable", systemImage: "cpu",
                        description: Text("No valid runtime observation has been supplied."))
                }
            }.padding(24)
        }
    }
}
