import Foundation

@main struct PlaybackContractTests {
    static func main() throws {
        precondition(PlaybackJob.localReviewAvailable(hasPlayer:false,paused:false,rate:0,compositionActive:false))
        precondition(PlaybackJob.localReviewAvailable(hasPlayer:true,paused:true,rate:0,compositionActive:false))
        precondition(!PlaybackJob.localReviewAvailable(hasPlayer:true,paused:false,rate:0,compositionActive:false))
        precondition(!PlaybackJob.localReviewAvailable(hasPlayer:true,paused:false,rate:1,compositionActive:false))
        precondition(!PlaybackJob.localReviewAvailable(hasPlayer:true,paused:true,rate:1,compositionActive:false))
        precondition(!PlaybackJob.localReviewAvailable(hasPlayer:true,paused:true,rate:0,compositionActive:true))
        precondition(!PlaybackJob.localReviewAvailable(hasPlayer:false,paused:false,rate:0,compositionActive:true))
        let a = String(repeating:"a",count:64), b = String(repeating:"b",count:64), hash = String(repeating:"c",count:64)
        func segment(_ id:String,_ start:Int,_ end:Int,_ offset:Int) -> [String:Any] {
            ["source":["asset_id":id,"revision":"r1"],"source_start_us":start,"source_end_us":end,"timeline_start_us":offset,"duration_us":end-start]
        }
        let rows = [segment(a,2_000_000,4_000_000,0),segment(b,1_000_000,4_000_000,2_000_000),segment(a,5_000_000,6_000_000,5_000_000)]
        let manifest:[String:Any] = ["schema_version":1,"composition_revision":hash,"plan_id":hash,"duration_us":6_000_000,"rate":1_000_000,"surface":"native_apple_agent","network_allowed":false,"canvas":["width":1080,"height":1920,"fit":"contain"],"audio":"preserve","segments":rows,"captions":[["start_us":2_000_000,"end_us":3_000_000,"text":"Hello","provenance":"operator_authored"]]]
        let raw:[String:Any] = ["session_id":String(repeating:"d",count:32),"manifest_id":hash,"manifest":manifest,"deadline_seconds":180,"sources":[["asset_id":a,"revision":"r1","local_identifier":"local/a"],["asset_id":b,"revision":"r1","local_identifier":"local/b"]]]
        let job = try PlaybackJob.parse(raw)
        precondition(job.segments.count == 3 && job.segments[2].offset == 5_000_000 && job.preserveAudio)
        precondition(job.caption(at:1_999_999) == "" && job.caption(at:2_000_000) == "Hello" && job.caption(at:3_000_000) == "")
        precondition(job.preparationBudget(elapsed:0) == 30 && job.preparationBudget(elapsed:157) == 2 && job.preparationBudget(elapsed:158) == nil)
        let contain = PlaybackJob.contain(sourceWidth:1920,sourceHeight:1080,width:1080,height:1920)!
        precondition(contain.scale == 0.5625 && contain.x == 0 && contain.y == 656.25)
        precondition(PlaybackJob.contain(sourceWidth:0,sourceHeight:1080,width:1080,height:1920) == nil)
        func reject(_ value:[String:Any]) { do { _ = try PlaybackJob.parse(value); fatalError("accepted invalid manifest") } catch {} }
        for (key,value) in [("network_allowed",true as Any),("network_allowed",0),("rate",1),("audio","mix"),("duration_us",6_000_001),("duration_us",true),("extra","url"),("canvas",["width":3840,"height":2160,"fit":"contain"])] {
            var m = manifest; m[key]=value; var bad=raw; bad["manifest"]=m; reject(bad)
        }
        var broken=rows; broken[1]["timeline_start_us"]=2_000_001
        var m=manifest; m["segments"]=broken; var bad=raw; bad["manifest"]=m; reject(bad)
        bad=raw; bad["sources"]=[]; reject(bad)
        bad=raw; bad["deadline_seconds"]=181; reject(bad)
        bad=raw; bad["session_id"]="../other"; reject(bad)
        m=manifest; m["audio"]="remove"; var silent=raw; silent["manifest"]=m
        let silentJob=try PlaybackJob.parse(silent); precondition(!silentJob.preserveAudio)
        print("Playback contract, interval, caption, framing, deadline and rejection checks passed")
    }
}
