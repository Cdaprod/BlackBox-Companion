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


/// Bounded exact-window offer. The native agent never derives new work from
/// a recording merely because it is nearby on a capture timeline.
public struct SharedTemporalWindow {
    public let slot:Int
    public let start:Double
    public let end:Double
    public var requested:[Double] {[0.14,0.50,0.84].map {start+(end-start)*$0}}
    public static func parse(_ raw:[String:Any],parent:String,acquisition:String,local:String,revision:String,duration:Double,now:Double) throws -> [Self] {
        func number(_ value:Any?)->Double? {
            guard let n=value as? NSNumber,CFGetTypeID(n) != CFBooleanGetTypeID(),n.doubleValue.isFinite else {return nil}
            return n.doubleValue
        }
        func flag(_ key:String,_ expected:Bool)->Bool {
            guard let n=raw[key] as? NSNumber,CFGetTypeID(n)==CFBooleanGetTypeID() else {return false}
            return n.boolValue==expected
        }
        guard duration.isFinite,duration>20,duration<=120,
              raw["parent_key"] as? String == parent,raw["acquisition_id"] as? String == acquisition,
              raw["local_identifier"] as? String == local,raw["revision"] as? String == revision,
              number(raw["duration"])==duration,flag("network_allowed",false),flag("publication_authorized",false),
              number(raw["max_windows"])==2,
              let expires=number(raw["expires_at"]),expires>now,expires-now<=180,
              let windows=raw["windows"] as? [[String:Any]],(1...2).contains(windows.count)
        else {throw AnalysisSamplingPolicy.Invalid.sampling}
        let count=Int(ceil(duration/20))
        var seen=Set<Int>()
        return try windows.map {w in
            guard let value=number(w["slot"]),value.rounded()==value,value>=0,value<Double(count),
                  let start=number(w["start"]),let end=number(w["end"]),
                  w["kinds"] as? [String] == ["perception"] else {throw AnalysisSamplingPolicy.Invalid.sampling}
            let slot=Int(value)
            let expectedStart=duration*Double(slot)/Double(count),expectedEnd=duration*Double(slot+1)/Double(count)
            guard seen.insert(slot).inserted,start>=0,end>start,end<=duration,
                  abs(start-expectedStart)<0.000001,abs(end-expectedEnd)<0.000001
            else {throw AnalysisSamplingPolicy.Invalid.sampling}
            return Self(slot:slot,start:start,end:end)
        }
    }
}
