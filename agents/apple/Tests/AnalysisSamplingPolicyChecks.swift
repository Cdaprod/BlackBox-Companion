// Run with AnalysisSamplingPolicy.swift as a concatenated Swift script.
// No PhotoKit, network, or production media access.
import Foundation

func samplingFixture(_ json: String) throws -> AnalysisSamplingPolicy {
    let raw = try JSONSerialization.jsonObject(with: Data(json.utf8)) as! [String: Any]
    return try AnalysisSamplingPolicy.parse(raw)
}
let base = #""max_edge":768,"max_frames":3,"fractions":[0.14,0.5,0.84]"#
let local = try samplingFixture("{" + base + "}")
precondition(!local.networkAllowed && local.maxEdge == 768 && local.fractions == [0.14,0.5,0.84])
let explicitLocal = try samplingFixture("{" + base + #","network_access":false}"#)
precondition(!explicitLocal.networkAllowed)
let explicitNetwork = try samplingFixture("{" + base + #","network_access":true}"#)
precondition(explicitNetwork.networkAllowed)
for raw in [
    "{" + base + #","network_access":1}"#,
    "{" + base + #","network_access":"true"}"#,
    #"{"max_edge":769,"max_frames":3,"fractions":[0.14,0.5,0.84]}"#,
    #"{"max_edge":768,"max_frames":3,"fractions":[0.5,0.14,0.84]}"#,
    #"{"max_edge":768,"max_frames":3,"fractions":[0.14,0.5,1.84]}"#,
    #"{"max_edge":true,"max_frames":3,"fractions":[0.14,0.5,0.84]}"#,
    #"{"max_edge":768,"max_frames":3,"fractions":[false,0.5,0.84]}"#
] {
    do { _ = try samplingFixture(raw); fatalError("Invalid sampling accepted") }
    catch AnalysisSamplingPolicy.Invalid.sampling { }
}
print("10 sampling policy checks passed")


let duration=41.0
let offer:[String:Any]=["parent_key":"parent","acquisition_id":"receipt","local_identifier":"local","revision":"revision","duration":duration,"network_allowed":false,"publication_authorized":false,"max_windows":2,"expires_at":1100.0,"windows":[["slot":0,"start":0.0,"end":duration/3,"kinds":["perception"]],["slot":1,"start":duration/3,"end":duration*2/3,"kinds":["perception"]]]]
func windows(_ offer:[String:Any]) throws -> [SharedTemporalWindow] {
    try SharedTemporalWindow.parse(offer,parent:"parent",acquisition:"receipt",local:"local",revision:"revision",duration:41,now:1000)
}
let accepted=try windows(offer)
precondition(accepted.count==2 && accepted[0].requested.count==3 && accepted[1].slot==1)
let invalid:[(String,Any)]=[("network_allowed",true),("network_allowed",0),("publication_authorized",true),("revision","stale"),("parent_key","foreign"),("acquisition_id","wrong"),("expires_at",999),("max_windows",3),("windows",[["slot":0,"start":0.0,"end":20.0,"kinds":["perception"]]]),("windows",[["slot":true,"start":0.0,"end":duration/3,"kinds":["perception"]]]),("windows",[["slot":0,"start":0.0,"end":duration/3,"kinds":["understanding"]]])]
for (key,value) in invalid {
    var bad=offer;bad[key]=value
    do {_=try windows(bad);fatalError("Invalid shared window offer accepted")}catch AnalysisSamplingPolicy.Invalid.sampling {}
}
print("12 shared temporal window offer checks passed")
