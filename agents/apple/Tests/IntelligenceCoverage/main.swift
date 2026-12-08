import Foundation
let visual = IntelligenceSnapshot.Coverage(layer: .l3Visual, present: 8, eligible: 10)
let text = IntelligenceSnapshot.Coverage(layer: .l3Text, present: 7, eligible: 10)
func snapshot(_ rows: [IntelligenceSnapshot.Coverage], eligible: Int? = 10) -> IntelligenceSnapshot {
    .init(observedAt: Date(), eligibleVideos: eligible, committedVectorsPerHour: nil, coverage: rows, stages: [])
}
let s = snapshot([visual, text])
precondition(s.coverageFor(.l3Visual)?.fraction == 0.8)
precondition(s.coverageFor(.l3Text)?.fraction == 0.7)
precondition(s.coverageFor(.l3) == nil)
precondition(snapshot([visual, visual]).coverageFor(.l3Visual) == nil)
precondition(snapshot([visual], eligible: 11).coverageFor(.l3Visual) == nil)
precondition(snapshot([visual], eligible: nil).coverageFor(.l3Visual) == nil)
let union = IntelligenceSnapshot.Coverage(layer: .l3, present: 9, eligible: 10)
precondition(snapshot([visual, text, union]).coverageFor(.l3)?.present == 9)
print("7 coverage checks passed")
