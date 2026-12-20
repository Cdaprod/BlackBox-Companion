#if os(macOS)
import Foundation
import AVFoundation
import XCTest
@testable import AppleMediaCore

/// Independent decoder checks against generated, time-varying sources.
/// No Photos access, publication, or production execution grant.
final class CompositionEncodingTests: XCTestCase {
    func testRenderAdmissionClosesDuringUpdateWithoutCancellingExecution() {
        XCTAssertTrue(RenderAdmissionPolicy.canAdmit(photosAuthorized:true,updateRequested:false,previewLoading:false))
        XCTAssertFalse(RenderAdmissionPolicy.canAdmit(photosAuthorized:true,updateRequested:true,previewLoading:false))
        XCTAssertTrue(RenderAdmissionPolicy.canContinue(photosAuthorized:true,previewLoading:false,requiresLocalReview:true,localReviewAvailable:true))
    }

    func testRenderLocalAuthorityTruthTable() {
        for photos in [false,true] {
            for preview in [false,true] {
                for update in [false,true] {
                    XCTAssertEqual(RenderAdmissionPolicy.canAdmit(photosAuthorized:photos,updateRequested:update,previewLoading:preview),photos && !update && !preview)
                }
                for local in [false,true] {
                    for available in [false,true] {
                        XCTAssertEqual(RenderAdmissionPolicy.canContinue(photosAuthorized:photos,previewLoading:preview,requiresLocalReview:local,localReviewAvailable:available),photos && !preview && (!local || available))
                    }
                }
            }
        }
    }

    @MainActor func testFidelityRejectsShiftedAndUnrelatedPCM() {
        var rng:UInt64=17
        let samples:[Float]=(0..<19200).map{_ in
            rng=rng &* 6364136223846793005 &+ 1
            return Float(Int((rng>>40)&65535)-32768)/65536
        }
        let same=CompositionFidelity.comparePCM(samples,samples)
        XCTAssertEqual(same["state"] as? String,"matched")
        XCTAssertEqual(same["lag_us"] as? Int,0)
        let oneSample=[Float(0)]+Array(samples.dropLast())
        let phase=CompositionFidelity.comparePCM(samples,oneSample)
        XCTAssertEqual(phase["state"] as? String,"matched")
        XCTAssertEqual(phase["lag_us"] as? Int,63)
        XCTAssertGreaterThan(phase["correlation_ppm"] as? Int ?? 0,990000)
        let shifted=Array(repeating:Float(0),count:960)+Array(samples.dropLast(960))
        let late=CompositionFidelity.comparePCM(samples,shifted)
        XCTAssertEqual(late["state"] as? String,"mismatch")
        XCTAssertEqual(late["lag_us"] as? Int,60000)
        XCTAssertEqual(CompositionFidelity.comparePCM(samples,samples.map{-$0})["state"] as? String,"mismatch")
        let silent=Array(repeating:Float(0),count:samples.count)
        XCTAssertEqual(CompositionFidelity.comparePCM(silent,silent)["state"] as? String,"silent")
    }

    @MainActor func testManagedReplacementNeverPointsIntoReleasedDirectory() throws {
        let fm=FileManager.default
        let root=fm.temporaryDirectory.appendingPathComponent("ReplacementFixture-"+UUID().uuidString)
        let staging=root.appendingPathComponent("lease")
        try fm.createDirectory(at:staging,withIntermediateDirectories:true)
        defer {try? fm.removeItem(at:root)}
        let managed=staging.appendingPathComponent("source.mov")
        let local=root.appendingPathComponent("local.mov")
        try Data([1,2,3]).write(to:managed)
        try Data([1,2,3]).write(to:local)
        XCTAssertFalse(CompositionEncoding.replacementURL(managed,managed:managed))
        XCTAssertTrue(CompositionEncoding.replacementURL(local,managed:managed))
        let alias=root.appendingPathComponent("alias.mov")
        try fm.createSymbolicLink(at:alias,withDestinationURL:managed)
        XCTAssertFalse(CompositionEncoding.replacementURL(alias,managed:managed))
        XCTAssertFalse(CompositionEncoding.replacementURL(URL(string:"https://example.invalid/source.mov")!,managed:managed))
    }

    @MainActor func testManagedOriginalEarlyReleaseRequiresIdenticalBytes() async throws {
        let fm=FileManager.default
        let root=fm.temporaryDirectory.appendingPathComponent("ManagedReleaseFixture-"+UUID().uuidString)
        let spool=root.appendingPathComponent("lease")
        try fm.createDirectory(at:spool,withIntermediateDirectories:true)
        defer {try? fm.removeItem(at:root)}
        let managed=spool.appendingPathComponent("source.mov"),local=root.appendingPathComponent("local.mov")
        try Data([1,2,3]).write(to:managed)
        let staged=AVURLAsset(url:managed),candidate=AVURLAsset(url:local)
        try Data([1,2,4]).write(to:local)
        var released=false
        let rejected=try await CompositionEncoding.selectManagedOriginal(staged,candidate:candidate,check:{},release:{released=true})
        XCTAssertFalse(rejected.2);XCTAssertFalse(released);XCTAssertEqual(rejected.0.url,managed)
        try Data([1,2,3]).write(to:local)
        do {
            _=try await CompositionEncoding.selectManagedOriginal(staged,candidate:candidate,check:{throw CancellationError()},release:{released=true})
            XCTFail("Cancelled execution must not release a source")
        } catch is CancellationError {}
        XCTAssertFalse(released)
        let promoted=try await CompositionEncoding.selectManagedOriginal(staged,candidate:candidate,check:{},release:{
            try fm.removeItem(at:spool);released=true
        })
        XCTAssertTrue(promoted.2);XCTAssertTrue(released);XCTAssertEqual(promoted.0.url,local)
        XCTAssertEqual(promoted.1,rejected.1)
        XCTAssertFalse(fm.fileExists(atPath:managed.path))
        XCTAssertEqual(try Data(contentsOf:local),Data([1,2,3]))
    }

    @MainActor func testMonitorCancellationDoesNotHideAuthorityFailure() {
        XCTAssertTrue(CompositionEncoding.monitorCancelled(CancellationError(),taskCancelled:true))
        XCTAssertTrue(CompositionEncoding.monitorCancelled(URLError(.cancelled),taskCancelled:true))
        XCTAssertFalse(CompositionEncoding.monitorCancelled(URLError(.cancelled),taskCancelled:false))
        XCTAssertFalse(CompositionEncoding.monitorCancelled(URLError(.timedOut),taskCancelled:true))
        XCTAssertFalse(CompositionEncoding.monitorCancelled(URLError(.networkConnectionLost),taskCancelled:true))
        XCTAssertFalse(CompositionEncoding.monitorCancelled(CompositionEncoding.Failure.inactive,taskCancelled:true))
        XCTAssertEqual(CompositionEncoding.failureCode(URLError(.timedOut)),"transport_error_-1001")
    }

    @MainActor func testNormalize44kAudioWithoutVideoReencoding() async throws {
        let ffmpeg=try tool("ffmpeg"), ffprobe=try tool("ffprobe")
        let fm=FileManager.default,root=fm.temporaryDirectory.appendingPathComponent("NativeAudioFixture-"+UUID().uuidString)
        try fm.createDirectory(at:root,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        defer {try? fm.removeItem(at:root)}
        let input=root.appendingPathComponent("original.mp4"),output=root.appendingPathComponent("normalized.mp4")
        _=try command(ffmpeg,["-nostdin","-v","error","-f","lavfi","-i","testsrc2=s=320x240:r=30:d=2",
            "-f","lavfi","-i","sine=frequency=440:sample_rate=44100:duration=2",
            "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-ar","44100","-shortest",input.path])
        try await CompositionEncoding.normalizeAudio(input,to:output,maximumBytes:8*1024*1024,check:{})
        func videoHash(_ url:URL)throws->Data {
            try command(ffmpeg,["-v","error","-i",url.path,"-map","0:v:0","-c","copy","-f","hash","-hash","sha256","pipe:1"])
        }
        XCTAssertEqual(try videoHash(input),try videoHash(output))
        let rate=try command(ffprobe,["-v","error","-select_streams","a:0","-show_entries","stream=sample_rate","-of","default=nw=1:nk=1",output.path])
        XCTAssertEqual(String(decoding:rate,as:UTF8.self).trimmingCharacters(in:.whitespacesAndNewlines),"48000")
        XCTAssertGreaterThan(correlation(try audio(ffmpeg,input,0.5),try audio(ffmpeg,output,0.5)),0.95)
        _=try command(ffmpeg,["-v","error","-xerror","-i",output.path,"-f","null","-"])
    }

    private func command(_ executable: String, _ args: [String]) throws -> Data {
        let process = Process()
        let pipe = Pipe()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = args
        process.standardOutput = pipe
        process.standardError = FileHandle.standardError
        try process.run()
        let result = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw CompositionEncoding.Failure.export }
        return result
    }

    private func tool(_ name: String) throws -> String {
        let env = ProcessInfo.processInfo.environment
        let paths = (env["PATH"] ?? "").split(separator: ":").map(String.init) + ["/opt/homebrew/bin", "/usr/local/bin"]
        guard let path = paths.map({ $0+"/"+name }).first(where: { FileManager.default.isExecutableFile(atPath: $0) })
        else { throw XCTSkip("Independent FFmpeg decoder unavailable") }
        return path
    }

    private func source(_ ffmpeg: String, _ output: URL, colors: [String], frequencies: [Int]) throws {
        var args = ["-nostdin","-v","error","-y"]
        for i in 0..<2 {
            args += ["-f","lavfi","-i","color=c="+colors[i]+":s=320x240:r=30:d=1",
                     "-f","lavfi","-i","sine=frequency=\(frequencies[i]):sample_rate=48000:duration=1"]
        }
        _ = try command(ffmpeg, args + ["-filter_complex","[0:v][1:a][2:v][3:a]concat=n=2:v=1:a=1[v][a]",
            "-map","[v]","-map","[a]","-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-ar","48000",
            "-movflags","+faststart",output.path])
    }

    private func frame(_ ffmpeg: String, _ url: URL, _ seconds: Double, edge: Bool = false) throws -> [UInt8] {
        let filter = edge ? "crop=2:2:0:0,scale=1:1" : "crop=2:2:(iw-2)/2:(ih-2)/2,scale=1:1"
        return Array(try command(ffmpeg,["-nostdin","-v","error","-ss",String(seconds),"-i",url.path,
            "-frames:v","1","-vf",filter,"-pix_fmt","rgb24","-f","rawvideo","pipe:1"]))
    }

    private func audio(_ ffmpeg: String, _ url: URL, _ seconds: Double) throws -> [Double] {
        let raw = Array(try command(ffmpeg,["-nostdin","-v","error","-ss",String(seconds),"-i",url.path,
            "-t","0.2","-vn","-ac","1","-ar","8000","-f","s16le","pipe:1"]))
        return stride(from:0,to:raw.count-1,by:2).map {
            Double(Int16(bitPattern: UInt16(raw[$0]) | UInt16(raw[$0+1]) << 8))
        }
    }

    private func correlation(_ a: [Double], _ b: [Double]) -> Double {
        guard a.count >= 1500, b.count >= 1500 else { return 0 }
        // Allow only a small decoder/encoder phase offset, not a shifted passage.
        return (-32...32).map { lag -> Double in
            let x = max(0,-lag), y = max(0,lag), n = min(a.count-x,b.count-y)
            var xy=0.0, xx=0.0, yy=0.0
            for k in 0..<n { let s=a[x+k], t=b[y+k]; xy+=s*t; xx+=s*s; yy+=t*t }
            return xx>0 && yy>0 ? xy/sqrt(xx*yy) : 0
        }.max() ?? 0
    }

    private func job(width: Int, height: Int, independent:Bool=false) throws -> PlaybackJob {
        let a=String(repeating:"a",count:64), b=String(repeating:"b",count:64), h=String(repeating:"c",count:64)
        func segment(_ id: String,_ start: Int,_ offset: Int,_ duration:Int=600_000) -> [String:Any] {
            ["source":["asset_id":id,"revision":"fixture-r1"],"source_start_us":start,
             "source_end_us":start+duration,"timeline_start_us":offset,"duration_us":duration]
        }
        var manifest: [String:Any] = ["schema_version":1,"composition_revision":h,"plan_id":h,
            "duration_us":1_800_000,"rate":1_000_000,"surface":"native_apple_agent","network_allowed":false,
            "canvas":["width":width,"height":height,"fit":"contain"],"audio":"preserve",
            "segments":[segment(a,1_200_000,0),segment(b,200_000,600_000),segment(a,200_000,1_200_000)],
            "captions":[]]
        if independent {
            manifest["schema_version"]=2;manifest["surface"]="native_apple_render"
            manifest["dialogue_segments"]=[segment(a,200_000,0),segment(a,1_200_000,600_000,468_000),segment(a,200_000,1_068_000,732_000)]
        }
        let raw:[String:Any] = ["session_id":String(repeating:"d",count:32),"manifest_id":h,
            "manifest":manifest,"deadline_seconds":180,"sources":[
                ["asset_id":a,"revision":"fixture-r1","local_identifier":"a"],
                ["asset_id":b,"revision":"fixture-r1","local_identifier":"b"]]]
        if independent {
            XCTAssertThrowsError(try PlaybackJob.parse(raw))
            var invalid=raw;var m=manifest;m["network_allowed"]=true;invalid["manifest"]=m
            XCTAssertThrowsError(try PlaybackJob.parseRender(invalid))
            m=manifest;m["dialogue_segments"]=[segment(a,200_000,600_000)];invalid["manifest"]=m
            XCTAssertThrowsError(try PlaybackJob.parseRender(invalid))
            return try PlaybackJob.parseRender(raw)
        }
        return try PlaybackJob.parse(raw)
    }

    @MainActor func testRenderOnlyIndependentDialogueOverBRoll() async throws {
        let ffmpeg=try tool("ffmpeg")
        let fm=FileManager.default,root=fm.temporaryDirectory.appendingPathComponent("NativeTrackFixture-"+UUID().uuidString)
        try fm.createDirectory(at:root,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        defer {try? fm.removeItem(at:root)}
        let a=root.appendingPathComponent("a.mp4"),b=root.appendingPathComponent("b.mp4")
        try source(ffmpeg,a,colors:["red","green"],frequencies:[440,660])
        try source(ffmpeg,b,colors:["blue","yellow"],frequencies:[880,1100])
        let spec=try job(width:1280,height:720,independent:true)
        XCTAssertEqual(spec.dialogueSegments?.count,3)
        let prepared=try await CompositionPlayback.assemble(spec,seconds:20,resolveOriginal:{s,_ in
            AVURLAsset(url:s.localIdentifier=="a" ? a:b)
        },sourcesCurrent:{true})
        var outputURL:URL?
        try await CompositionEncoding.withOutput(prepared,maximumBytes:8*1024*1024,seconds:60,authorize:{},consume:{output in
            outputURL=output
            let originals=["a":AVURLAsset(url:a),"b":AVURLAsset(url:b)]
            let refs=Dictionary(uniqueKeysWithValues:spec.sources.map{($0.assetID,originals[$0.localIdentifier]!)})
            let evidence=try await CompositionFidelity.observe(spec,originals:refs,output:output,check:{})
            XCTAssertEqual(evidence["schema_version"] as? Int,2)
            XCTAssertEqual(evidence["method"] as? String,"native_independent_tracks_v2")
            let rows=try XCTUnwrap(evidence["segments"] as? [[String:Any]])
            let first=try XCTUnwrap(rows.first)
            XCTAssertEqual((first["source_stream"] as? [String:Any])?["natural_width_milli"] as? Int,320000)
            XCTAssertEqual((first["output_stream"] as? [String:Any])?["natural_width_milli"] as? Int,1280000)
            let firstFrame=try XCTUnwrap((first["frames"] as? [[String:Any]])?.first)
            XCTAssertEqual((firstFrame["channel_mae_ppm"] as? [Int])?.count,3)
            XCTAssertEqual((firstFrame["source_mean_rgb"] as? [Int])?.count,3)
            XCTAssertEqual((firstFrame["output_mean_rgb"] as? [Int])?.count,3)
            XCTAssertNotNil(firstFrame["border_mae_ppm"])
            XCTAssertNotNil(firstFrame["center_mae_ppm"])
            let sourceAt=try XCTUnwrap(firstFrame["source_requested_us"] as? Int64)
            let outputAt=try XCTUnwrap(firstFrame["output_actual_us"] as? Int64)
            XCTAssertEqual(sourceAt,1_200_000+outputAt)
            XCTAssertEqual(firstFrame["source_mapped_output_us"] as? Int64,sourceAt)
            XCTAssertEqual((firstFrame["source_geometry"] as? [String:Any])?["comparison_space"] as? String,"sRGB_8bit_contain")
            XCTAssertEqual(rows.count,6)
            for (index,row) in rows.enumerated() {
                let frames=try XCTUnwrap(row["frames"] as? [[String:Any]])
                if index<3 {
                    XCTAssertEqual(row["role"] as? String,"picture")
                    XCTAssertNil(row["audio"]);XCTAssertEqual(frames.count,3)
                    XCTAssertTrue(frames.allSatisfy{($0["rgb_mae_ppm"] as? Int ?? 1000000)<=80000})
                } else {
                    XCTAssertEqual(row["role"] as? String,"dialogue")
                    XCTAssertTrue(frames.isEmpty)
                    let audio=try XCTUnwrap(row["audio"] as? [String:Any])
                    XCTAssertTrue(["matched","ambiguous"].contains(audio["state"] as? String ?? ""))
                    XCTAssertGreaterThanOrEqual(audio["correlation_ppm"] as? Int ?? 0,900000)
                    if index==4 {
                        XCTAssertEqual(audio["duration_us"] as? Int64,400_000)
                        XCTAssertEqual(audio["offset_us"] as? Int64,34_000)
                    }
                }
            }
            let picture=try frame(ffmpeg,output,0.9)
            XCTAssertGreaterThan(picture[2],200)
            let wanted=try audio(ffmpeg,a,1.4)
            let actual=try audio(ffmpeg,output,0.8)
            let unwanted=try audio(ffmpeg,b,0.4)
            XCTAssertGreaterThan(correlation(wanted,actual),0.95)
            XCTAssertLessThan(abs(correlation(unwanted,actual)),0.1)
            _=try command(ffmpeg,["-nostdin","-v","error","-xerror","-i",output.path,"-f","null","-"])
        })
        XCTAssertFalse(fm.fileExists(atPath:try XCTUnwrap(outputURL).deletingLastPathComponent().path))
    }

    @MainActor func testScopedTechnicalMetadataWithoutMediaOutput() async throws {
        let ffmpeg=try tool("ffmpeg")
        let fm=FileManager.default,root=fm.temporaryDirectory.appendingPathComponent("NativeTechnicalFixture-"+UUID().uuidString)
        try fm.createDirectory(at:root,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        defer {try? fm.removeItem(at:root)}
        let input=root.appendingPathComponent("technical.mp4")
        _=try command(ffmpeg,["-nostdin","-v","error","-f","lavfi","-i","testsrc2=s=320x240:r=30:d=2",
            "-c:v","libx264","-pix_fmt","yuv420p","-x264-params","colorprim=bt709:transfer=bt709:colormatrix=bt709","-color_primaries","bt709","-color_trc","bt709","-colorspace","bt709","-movflags","+write_colr",input.path])
        let raw:[String:Any]=["inspection_id":String(repeating:"a",count:32),"local_identifier":"fixture","revision":"r1",
            "network_allowed":false,"deadline_seconds":120,"technical_interval":["start":200000,"end":1400000]]
        let job=try CapabilityJob.parse(raw)
        let interval=try XCTUnwrap(job.technicalInterval)
        for invalid:[String:Any] in [["start":-1,"end":1400000],["start":100,"end":200],["start":200000,"end":1400000,"url":"private"]] {
            var bad=raw;bad["technical_interval"]=invalid
            XCTAssertThrowsError(try CapabilityJob.parse(bad))
        }
        let evidence=try await MediaAccess.technicalMetadata(AVURLAsset(url:input),interval:interval)
        XCTAssertEqual(evidence["codec_fourcc"] as? Int64,Int64(kCMVideoCodecType_H264))
        XCTAssertEqual(evidence["natural_width"] as? Int64,320)
        XCTAssertEqual(evidence["natural_height"] as? Int64,240)
        // Verify the fixture independently. Some AVFoundation versions omit
        // container color extensions; report unknown rather than infer a tag.
        let ffprobe=try tool("ffprobe")
        let tag=try command(ffprobe,["-v","error","-select_streams","v:0","-show_entries","stream=color_transfer","-of","default=nw=1:nk=1",input.path])
        XCTAssertEqual(String(decoding:tag,as:UTF8.self).trimmingCharacters(in:.whitespacesAndNewlines),"bt709")
        XCTAssertTrue(evidence["transfer"] is NSNull || evidence["transfer"] as? String=="ITU_R_709_2")
        let frames=try XCTUnwrap(evidence["frames"] as? [[String:Any]])
        XCTAssertEqual(frames.count,3)
        for (frame,at) in zip(frames,[500000,800000,1100000]) {
            XCTAssertEqual(frame["requested_us"] as? Int64,Int64(at))
            XCTAssertLessThanOrEqual(abs((frame["actual_us"] as? Int64 ?? -1000000)-Int64(at)),50000)
            XCTAssertEqual(frame["width"] as? Int,192)
            XCTAssertEqual(frame["height"] as? Int,144)
            XCTAssertEqual(Set(frame.keys),Set(["requested_us","actual_us","width","height","color_space"]))
        }
        XCTAssertEqual(try fm.contentsOfDirectory(atPath:root.path),["technical.mp4"])
    }

    @MainActor func testNonAlignedSixtyFPSIndependentPictureFidelity() async throws {
        let ffmpeg=try tool("ffmpeg")
        let fm=FileManager.default,root=fm.temporaryDirectory.appendingPathComponent("NativeTemporalFixture-"+UUID().uuidString)
        try fm.createDirectory(at:root,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        defer {try? fm.removeItem(at:root)}
        let a=root.appendingPathComponent("a.mp4"),b=root.appendingPathComponent("b.mp4")
        _=try command(ffmpeg,["-nostdin","-v","error","-f","lavfi","-i","testsrc2=s=320x180:r=30:d=5",
            "-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=5",
            "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-shortest",a.path])
        // Distinguish consecutive source frames, not merely constant-color clips.
        _=try command(ffmpeg,["-nostdin","-v","error","-f","lavfi","-i",
            "nullsrc=s=320x180:r=60:d=3,geq=lum='if(mod(N,2),220,32)':cb=128:cr=128",
            "-c:v","libx264","-pix_fmt","yuv420p",b.path])
        let aid=String(repeating:"a",count:64),bid=String(repeating:"b",count:64),hash=String(repeating:"c",count:64)
        func seg(_ id:String,_ start:Int,_ offset:Int,_ duration:Int)->[String:Any] {
            ["source":["asset_id":id,"revision":"fixture-r1"],"source_start_us":start,"source_end_us":start+duration,
             "timeline_start_us":offset,"duration_us":duration]
        }
        let manifest:[String:Any]=["schema_version":2,"composition_revision":hash,"plan_id":hash,
            "duration_us":4218000,"rate":1000000,"surface":"native_apple_render","network_allowed":false,
            "canvas":["width":1280,"height":720,"fit":"contain"],"audio":"preserve",
            "segments":[seg(aid,0,0,1668000),seg(bid,280000,1668000,1320000),seg(aid,2988000,2988000,1230000)],
            "dialogue_segments":[seg(aid,0,0,4218000)],"captions":[]]
        let job=try PlaybackJob.parseRender(["session_id":String(repeating:"d",count:32),"manifest_id":hash,
            "manifest":manifest,"deadline_seconds":180,"sources":[["asset_id":aid,"revision":"fixture-r1","local_identifier":"a"],
            ["asset_id":bid,"revision":"fixture-r1","local_identifier":"b"]]])
        let refs=[aid:AVURLAsset(url:a),bid:AVURLAsset(url:b)]
        let prepared=try await CompositionPlayback.assemble(job,seconds:20,resolveOriginal:{s,_ in refs[s.assetID]!},sourcesCurrent:{true})
        try await CompositionEncoding.withOutput(prepared,maximumBytes:32*1024*1024,seconds:60,authorize:{},consume:{output in
            let evidence=try await CompositionFidelity.observe(job,originals:refs,output:output,check:{})
            let rows=try XCTUnwrap(evidence["segments"] as? [[String:Any]])
            let frames=try XCTUnwrap(rows[1]["frames"] as? [[String:Any]])
            print("paired-time fixture",frames)
            XCTAssertEqual(frames.count,3)
            XCTAssertTrue(frames.allSatisfy{($0["rgb_mae_ppm"] as? Int ?? 1000000)<=80000})
        })
    }

    @MainActor func testMixedResolutionIndependentPictureFidelity() async throws {
        let ffmpeg=try tool("ffmpeg")
        let fm=FileManager.default,root=fm.temporaryDirectory.appendingPathComponent("NativeGeometryFixture-"+UUID().uuidString)
        try fm.createDirectory(at:root,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        defer {try? fm.removeItem(at:root)}
        let a=root.appendingPathComponent("a.mp4"),b=root.appendingPathComponent("b.mp4")
        try source(ffmpeg,a,colors:["red","green"],frequencies:[440,660])
        _=try command(ffmpeg,["-nostdin","-v","error","-f","lavfi","-i","testsrc2=s=1920x1080:r=30:d=2",
            "-f","lavfi","-i","sine=frequency=880:sample_rate=48000:duration=2",
            "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-shortest",b.path])
        let spec=try job(width:1280,height:720,independent:true)
        let prepared=try await CompositionPlayback.assemble(spec,seconds:20,resolveOriginal:{s,_ in
            AVURLAsset(url:s.localIdentifier=="a" ? a:b)
        },sourcesCurrent:{true})
        try await CompositionEncoding.withOutput(prepared,maximumBytes:32*1024*1024,seconds:60,authorize:{},consume:{output in
            let refs=Dictionary(uniqueKeysWithValues:spec.sources.map{($0.assetID,AVURLAsset(url:$0.localIdentifier=="a" ? a:b))})
            let measured=try await CompositionFidelity.observe(spec,originals:refs,output:output,check:{})
            let rows=try XCTUnwrap(measured["segments"] as? [[String:Any]])
            for row in rows.prefix(3) {
                let frames=try XCTUnwrap(row["frames"] as? [[String:Any]])
                print("geometry fixture picture errors",frames.compactMap{$0["rgb_mae_ppm"] as? Int})
                XCTAssertTrue(frames.allSatisfy{($0["rgb_mae_ppm"] as? Int ?? 1000000)<=80000})
            }
        })
    }

    @MainActor func testExactNativeIntervalsInTwoCanvasesAndCleanup() async throws {
        let ffmpeg=try tool("ffmpeg"), ffprobe=try tool("ffprobe")
        let fm=FileManager.default, root=fm.temporaryDirectory.appendingPathComponent("NativeEncodingFixture-"+UUID().uuidString)
        try fm.createDirectory(at:root,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        defer { try? fm.removeItem(at:root) }
        let a=root.appendingPathComponent("a.mp4"), b=root.appendingPathComponent("b.mp4")
        try source(ffmpeg,a,colors:["red","green"],frequencies:[440,660])
        try source(ffmpeg,b,colors:["blue","yellow"],frequencies:[880,1100])
        let intervals=[(a,1.5,0.3),(b,0.5,0.9),(a,0.5,1.5)]
        for (width,height) in [(1280,720),(1080,1920)] {
            let spec=try job(width:width,height:height)
            let prepared=try await CompositionPlayback.assemble(spec,seconds:20,resolveOriginal:{ s,_ in
                AVURLAsset(url:s.localIdentifier=="a" ? a:b)
            },sourcesCurrent:{true})
            var checks=0
            var leased: URL?
            try await CompositionEncoding.withOutput(prepared,maximumBytes:8*1024*1024,seconds:60,
                authorize:{ checks+=1 },consume:{ output in
                    leased=output
                    let originals=["a":AVURLAsset(url:a),"b":AVURLAsset(url:b)]
                    let refs=Dictionary(uniqueKeysWithValues:spec.sources.map{($0.assetID,originals[$0.localIdentifier]!)})
                    let measured=try await CompositionFidelity.observe(spec,originals:refs,output:output,check:{})
                    let rows=try XCTUnwrap(measured["segments"] as? [[String:Any]])
                    XCTAssertEqual(rows.count,3)
                    for row in rows {
                        let frames=try XCTUnwrap(row["frames"] as? [[String:Any]])
                        XCTAssertEqual(frames.count,3)
                        XCTAssertTrue(frames.allSatisfy{($0["rgb_mae_ppm"] as? Int ?? 1000000)<=80000})
                        let audio=try XCTUnwrap(row["audio"] as? [String:Any])
                        XCTAssertTrue(["matched","ambiguous"].contains(audio["state"] as? String ?? ""))
                    }
                    let raw=try command(ffprobe,["-v","error","-show_streams","-show_format","-of","json",output.path])
                    let probe=try XCTUnwrap(JSONSerialization.jsonObject(with:raw) as? [String:Any])
                    let streams=try XCTUnwrap(probe["streams"] as? [[String:Any]])
                    let video=try XCTUnwrap(streams.first{$0["codec_type"] as? String=="video"})
                    let sound=try XCTUnwrap(streams.first{$0["codec_type"] as? String=="audio"})
                    XCTAssertEqual(video["codec_name"] as? String,"h264")
                    XCTAssertEqual(video["pix_fmt"] as? String,"yuv420p")
                    XCTAssertEqual(video["width"] as? Int,width); XCTAssertEqual(video["height"] as? Int,height)
                    XCTAssertEqual(sound["codec_name"] as? String,"aac")
                    XCTAssertEqual(sound["sample_rate"] as? String,"48000")
                    _=try command(ffmpeg,["-nostdin","-v","error","-xerror","-i",output.path,"-f","null","-"])
                    for (original,sourceTime,outputTime) in intervals {
                        let expected=try frame(ffmpeg,original,sourceTime)
                        let actual=try frame(ffmpeg,output,outputTime)
                        XCTAssertEqual(expected.count,3); XCTAssertEqual(actual.count,3)
                        let error=zip(expected,actual).reduce(0){$0+abs(Int($1.0)-Int($1.1))}
                        XCTAssertLessThan(error,36)
                        let corr=correlation(try audio(ffmpeg,original,sourceTime-0.1),try audio(ffmpeg,output,outputTime-0.1))
                        XCTAssertGreaterThan(corr,0.95)
                        print("native-fidelity canvas=\(width)x\(height) timeline=\(outputTime) rgb_error=\(error) audio_corr=\(corr)")
                    }
                    if width<height { XCTAssertTrue(try frame(ffmpeg,output,0.3,edge:true).allSatisfy{$0<20}) }
                })
            XCTAssertGreaterThanOrEqual(checks,4)
            XCTAssertFalse(fm.fileExists(atPath:try XCTUnwrap(leased).deletingLastPathComponent().path))
            // Denial is not a media-writing or consumption authority.
            var consumed=false
            do {
                try await CompositionEncoding.withOutput(prepared,maximumBytes:8*1024*1024,seconds:60,
                    authorize:{throw CompositionEncoding.Failure.inactive},consume:{_ in consumed=true})
                XCTFail("Unapproved encoding accepted")
            } catch CompositionEncoding.Failure.inactive {}
            XCTAssertFalse(consumed)
            if width==1280 {
                var revoked=false, cancelledOutput: URL?
                do {
                    try await CompositionEncoding.withOutput(prepared,maximumBytes:8*1024*1024,seconds:60,
                        authorize:{if revoked {throw CompositionEncoding.Failure.inactive}},
                        consume:{url in cancelledOutput=url; revoked=true})
                    XCTFail("Revoked encoding reported success")
                } catch CompositionEncoding.Failure.inactive {}
                XCTAssertFalse(fm.fileExists(atPath:try XCTUnwrap(cancelledOutput).deletingLastPathComponent().path))
                // An interrupted consumer must release the same private file lease.
                var interruptedOutput: URL?
                let worker = Task { @MainActor in
                    try await CompositionEncoding.withOutput(prepared,maximumBytes:8*1024*1024,seconds:60,
                        authorize:{},consume:{ url in
                            interruptedOutput=url
                            try await Task.sleep(nanoseconds:30_000_000_000)
                        })
                }
                let deadline=ContinuousClock.now.advanced(by:.seconds(20))
                while interruptedOutput==nil && ContinuousClock.now<deadline {
                    try await Task.sleep(nanoseconds:50_000_000)
                }
                worker.cancel()
                do { try await worker.value; XCTFail("Cancelled encoding reported success") }
                catch is CancellationError {}
                XCTAssertFalse(fm.fileExists(atPath:try XCTUnwrap(interruptedOutput).deletingLastPathComponent().path))
            }
        }
    }
}
#endif


#if os(macOS)
final class SourceChunkRecoveryTests: XCTestCase {
    @MainActor func testTerminalReceiptsOverHTTP() async throws {
        // Real URLSession transport; the server injects faults at named checkpoints.
        let server = Process(), output = Pipe()
        server.executableURL=URL(fileURLWithPath:"/usr/bin/python3")
        server.arguments=["-u","-c","""
        import http.server,json,socket,time
        attempts={}
        applied={}
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length','0')))
                key=self.path
                attempts[key]=attempts.get(key,0)+1
                n=attempts[key]
                if key=='/lost' and n==1:
                    applied[key]=1
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                if key=='/not_received' and n==1:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                if key=='/failure_report' and n==1:
                    time.sleep(.4)
                    return
                if key=='/denied':
                    self.send_error(410)
                    return
                if key=='/counts':
                    body=json.dumps({'attempts':attempts,'applied':applied}).encode()
                else:
                    applied[key]=1
                    body=b'{"state":"ready"}'
                self.send_response(200)
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        print(server.server_port,flush=True)
        server.serve_forever()
        """]
        server.standardOutput=output
        try server.run()
        defer {server.terminate()}
        let portData=output.fileHandleForReading.availableData
        let port=try XCTUnwrap(String(data:portData,encoding:.utf8)?.trimmingCharacters(in:.whitespacesAndNewlines))
        let dir=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:true)
        defer {try? FileManager.default.removeItem(at:dir)}
        let config=dir.appendingPathComponent("client.json")
        try JSONSerialization.data(withJSONObject:["url":"http://127.0.0.1:"+port,
            "token":String(repeating:"a",count:32)]).write(to:config)
        let client=try CompanionClient(configuration:config)
        for path in ["lost","not_received","failure_report"] {
            let reply=try await TerminalReceiptRecovery.send(operation:{
                try await client.post(path,["receipt":"same"],timeout:0.1)
            },delay:{_ in})
            XCTAssertEqual(reply["state"] as? String,"ready")
        }
        do {
            _=try await TerminalReceiptRecovery.send(operation:{
                try await client.post("denied",timeout:1)
            },delay:{_ in})
            XCTFail("Expected denial")
        } catch {}
        let counts=try await client.post("counts",timeout:1)
        let attempts=try XCTUnwrap(counts["attempts"] as? [String:Int])
        XCTAssertEqual(attempts["/lost"],2)
        XCTAssertEqual(attempts["/not_received"],2)
        XCTAssertEqual(attempts["/failure_report"],2)
        XCTAssertEqual(attempts["/denied"],1)
    }

    func testTerminalReceiptRetriesOnlyAmbiguousResponses() async throws {
        for committed in [true,false] {
            var calls=0,applications=0
            var applied=false
            let reply=try await TerminalReceiptRecovery.send(operation:{
                calls+=1
                if calls==1 {
                    if committed {applied=true;applications+=1}
                    throw URLError(.networkConnectionLost)
                }
                if !applied {applied=true;applications+=1}
                return ["state":"ready"]
            },delay:{_ in})
            XCTAssertEqual(reply["state"] as? String,"ready")
            XCTAssertEqual(calls,2);XCTAssertEqual(applications,1)
        }
        var denied=0
        do {
            _=try await TerminalReceiptRecovery.send(operation:{
                denied+=1;throw CompanionClient.ClientError.response(410)
            },delay:{_ in})
            XCTFail("Denial must not retry")
        } catch {}
        XCTAssertEqual(denied,1)
    }

    func testTerminalReceiptTimeoutIsBounded() async {
        var calls=0
        do {
            _=try await TerminalReceiptRecovery.send(operation:{
                calls+=1;throw URLError(.timedOut)
            },delay:{_ in})
            XCTFail("Expected timeout")
        } catch {}
        XCTAssertEqual(calls,3)
    }
    @MainActor func testLostAcknowledgementDoesNotReplay() async throws {
        var sends=0,queries=0
        let bytes=Data([1,2,3])
        let result=try await SourceChunkRecovery.upload(offset:7,bytes:bytes,
            validate:{},active:{},send:{ offset,data in
                sends+=1
                XCTAssertEqual(offset,7);XCTAssertEqual(data,bytes)
                throw URLError(.networkConnectionLost)
            },query:{queries+=1;return 10},delay:{_ in XCTFail("Unexpected retry")})
        XCTAssertEqual(result,10);XCTAssertEqual(sends,1);XCTAssertEqual(queries,1)
    }

    @MainActor func testTimeoutBeforeCommitRetriesIdenticalBytes() async throws {
        var sends=0,delays:[UInt64]=[]
        let bytes=Data([4,5,6])
        let result=try await SourceChunkRecovery.upload(offset:0,bytes:bytes,
            validate:{},active:{},send:{ offset,data in
                sends+=1
                XCTAssertEqual(offset,0);XCTAssertEqual(data,bytes)
                if sends==1 {throw URLError(.timedOut)}
                return 3
            },query:{0},delay:{delays.append($0)})
        XCTAssertEqual(result,3);XCTAssertEqual(sends,2)
        XCTAssertEqual(delays,[200_000_000])
    }

    @MainActor func testRecoveryFailsClosed() async {
        for scenario in ["unexpected","exhausted","revoked","cancelled","denied","queryFailure","badAck"] {
            var sends=0,queries=0,delays:[UInt64]=[]
            do {
                _=try await SourceChunkRecovery.upload(offset:0,bytes:Data([1,2,3]),
                    validate:{},active:{
                        if scenario=="revoked" {throw CompanionClient.ClientError.response(403)}
                        if scenario=="cancelled" {throw CancellationError()}
                    },send:{_,_ in
                        sends+=1
                        if scenario=="denied" {throw CompanionClient.ClientError.response(401)}
                        if scenario=="badAck" {return 2}
                        throw URLError(.timedOut)
                    },query:{
                        queries+=1
                        if scenario=="queryFailure" {throw URLError(.timedOut)}
                        return scenario=="unexpected" ? 1 : 0
                    },delay:{delays.append($0)})
                XCTFail("Expected failure: "+scenario)
            } catch {
                XCTAssertEqual(sends,scenario=="exhausted" ? 3 : 1,scenario)
                XCTAssertEqual(queries,scenario=="exhausted" ? 3 :
                    (["unexpected","queryFailure"].contains(scenario) ? 1 : 0),scenario)
                XCTAssertEqual(delays,scenario=="exhausted" ? [200_000_000,400_000_000] : [],scenario)
            }
        }
    }
}
#endif
