import SwiftUI

struct ModelRuntimeView: View {
    let snapshot: ModelRuntimeSnapshot?
    let now: Date
    let corpusProjections: [SemanticProjection]
    let storedSpace: EmbeddingSpace?
    let history: [HistoricalInferenceEvidence]
    let preparedCaptions: [PreparedCaptionEvidence]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Model inspector").font(.title2.bold())
                Text("Observed runtimes, not training activity.").foregroundStyle(.secondary)
                GroupBox("Persisted model spaces · bounded catalog samples") {
                    VStack(alignment: .leading, spacing: 10) {
                        if corpusProjections.isEmpty {
                            Text("No scoped projection evidence supplied.").foregroundStyle(.secondary)
                        }
                        ForEach(Array(Set(corpusProjections.filter { $0.valid }.map { $0.space.signature })).sorted(), id: \.self) { signature in
                            if let item = corpusProjections.first(where: { $0.valid && $0.space.signature == signature }) {
                            VStack(alignment: .leading, spacing: 5) {
                                Text(item.space.model).font(.headline)
                                LabeledContent("Revision", value: item.space.revision)
                                LabeledContent("Dimensions", value: item.space.dimensions.formatted())
                                LabeledContent("Sample sets", value: corpusProjections.filter { $0.valid && $0.space.signature == signature }.map { $0.population.formatted() }.joined(separator: " + "))
                                LabeledContent("Observed", value: item.observedAt.formatted())
                                Text(item.space.signature).font(.caption).textSelection(.enabled)
                            }
                            Divider()
                            }
                        }
                        Text("These are persisted vector identities, not live model residency or total corpus coverage.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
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
                if !preparedCaptions.isEmpty {
                    GroupBox("Prepared caption publication · persisted producer identities") {
                        VStack(alignment: .leading, spacing: 8) {
                            ForEach(Array(Set(preparedCaptions.map(\.producer))).sorted(), id: \.self) { producer in
                                LabeledContent("Caption generator", value: producer)
                            }
                            ForEach(Array(Set(preparedCaptions.map { $0.embedding.space.signature })).sorted(), id: \.self) { signature in
                                if let space = preparedCaptions.first(where: { $0.embedding.space.signature == signature })?.embedding.space {
                                    LabeledContent("Text encoder", value: space.model)
                                    LabeledContent("Encoder revision", value: space.revision)
                                    LabeledContent("Text dimensions", value: space.dimensions.formatted())
                                    LabeledContent("Space signature", value: signature)
                                }
                            }
                            LabeledContent("Reviewed admissions", value: preparedCaptions.filter { $0.admissionMode == .reviewed }.count.formatted())
                            LabeledContent("Qualified model admissions", value: preparedCaptions.filter { $0.admissionMode == .model_inferred }.count.formatted())
                            Text("Counts cover the supplied selected-asset sample. Both modes are inferred observations, not operator-confirmed facts. Admission receipts do not measure inference latency or residency.")
                                .font(.caption).foregroundStyle(.secondary)
                        }.frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                    }
                }
                GroupBox("Completed selected-asset inference · historical measurements") {
                    VStack(alignment: .leading, spacing: 10) {
                        if history.isEmpty {
                            Text("No measured completed-job timing supplied.").foregroundStyle(.secondary)
                        }
                        ForEach(history) { item in
                            VStack(alignment: .leading, spacing: 4) {
                                Text(item.model).font(.headline)
                                Text(Date(timeIntervalSince1970: item.completedAt).formatted()).font(.caption).foregroundStyle(.secondary)
                                LabeledContent("Revision", value: item.revision)
                                LabeledContent("Recorded runtime", value: item.runtime ?? "Unavailable")
                                LabeledContent(item.kind.title, value: item.elapsedMilliseconds.formatted(.number.precision(.fractionLength(1))) + " ms")
                                LabeledContent("Exclusive batch images", value: item.batchImages.map { $0.formatted() } ?? "Unavailable")
                            }.textSelection(.enabled)
                            Divider()
                        }
                        Text("Historical elapsed times describe different measurement boundaries; they are not interchangeable or proof of current residency.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity, alignment: .leading)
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
                        description: Text("Live runtime telemetry is not connected to this scoped inspector yet. Persisted model evidence is shown above."))
                }
            }.padding(24)
        }
    }
}
