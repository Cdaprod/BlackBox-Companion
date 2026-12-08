import Foundation
import CoreFoundation

/// Parse the bridge's bounded analysis job contract. Missing network consent
/// means local-only; an explicit interactive preview has its own route.
public struct AnalysisSamplingPolicy {
    public enum Invalid: Error { case sampling }
    public let networkAllowed: Bool
    public let maxEdge: Int
    public let fractions: [Double]

    public static func parse(_ raw: [String: Any]) throws -> Self {
        func number(_ value: Any?) -> NSNumber? {
            guard let n = value as? NSNumber,
                  CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
            return n
        }
        guard let edge = number(raw["max_edge"]),
              edge.doubleValue.isFinite, edge.doubleValue.rounded() == edge.doubleValue,
              (1...768).contains(edge.doubleValue),
              let count = number(raw["max_frames"]),
              count.doubleValue == 3,
              let items = raw["fractions"] as? [Any], items.count == 3 else { throw Invalid.sampling }
        let fractions = items.compactMap { number($0)?.doubleValue }
        guard fractions.count == 3,
              fractions.allSatisfy({ $0.isFinite && (0...1).contains($0) }),
              fractions[0] < fractions[1], fractions[1] < fractions[2]
        else { throw Invalid.sampling }
        let network: Bool
        if let value = raw["network_access"] {
            guard let boolean = value as? NSNumber,
                  CFGetTypeID(boolean) == CFBooleanGetTypeID() else { throw Invalid.sampling }
            network = boolean.boolValue
        } else { network = false }
        return Self(networkAllowed: network, maxEdge: edge.intValue, fractions: fractions)
    }
}
