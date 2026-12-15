import Foundation
import AVFoundation
import CoreGraphics
import CoreMedia
import AudioToolbox

/// Independent sampled comparison of decoded originals and the final encoded
/// derivative. Never uses the composition assembler's intermediate pixels.
@MainActor enum CompositionFidelity {
    private static let rate=16_000
    private static func clock(_ us:Int64)->CMTime {CMTime(value:us,timescale:1_000_000)}
    private static func picture(_ asset:AVAsset,_ us:Int64,width:Int,height:Int) async throws -> ([UInt8],Int64) {
        let generator=AVAssetImageGenerator(asset:asset)
        generator.appliesPreferredTrackTransform=true
        generator.requestedTimeToleranceBefore=clock(33_334)
        generator.requestedTimeToleranceAfter=clock(33_334)
        generator.maximumSize=CGSize(width:192,height:192)
        let (image,actual)=try await generator.image(at:clock(us))
        guard actual.seconds.isFinite,abs(actual.seconds-Double(us)/1e6)<=0.05 else {throw PlaybackError.unsupported}
        var pixels=Array(repeating:UInt8(0),count:width*height*4)
        let scale=min(Double(width)/Double(image.width),Double(height)/Double(image.height))
        let w=Double(image.width)*scale,h=Double(image.height)*scale
        let ok=pixels.withUnsafeMutableBytes { bytes -> Bool in
            guard let ctx=CGContext(data:bytes.baseAddress,width:width,height:height,bitsPerComponent:8,
                 bytesPerRow:width*4,space:CGColorSpace(name:CGColorSpace.sRGB)!,
                 bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue) else {return false}
            ctx.setFillColor(CGColor(gray:0,alpha:1));ctx.fill(CGRect(x:0,y:0,width:width,height:height))
            ctx.interpolationQuality = .medium
            ctx.draw(image,in:CGRect(x:(Double(width)-w)/2,y:(Double(height)-h)/2,width:w,height:h))
            return true
        }
        guard ok else {throw PlaybackError.failed}
        return (pixels,Int64((actual.seconds*1e6).rounded()))
    }

    private static func pcm(_ asset:AVAsset,start:Int64,duration:Int64,
                            check:@MainActor () async throws->Void) async throws -> [Float]? {
        let tracks=try await asset.loadTracks(withMediaType:.audio)
        guard tracks.count<=1 else {throw PlaybackError.unsupported}
        guard let track=tracks.first else {return nil}
        let reader=try AVAssetReader(asset:asset)
        let output=AVAssetReaderTrackOutput(track:track,outputSettings:[
            AVFormatIDKey:kAudioFormatLinearPCM,AVSampleRateKey:rate,AVNumberOfChannelsKey:1,
            AVLinearPCMBitDepthKey:16,AVLinearPCMIsFloatKey:false,AVLinearPCMIsBigEndianKey:false,
            AVLinearPCMIsNonInterleaved:false])
        output.alwaysCopiesSampleData=false
        guard reader.canAdd(output) else {throw PlaybackError.unsupported}
        reader.add(output);reader.timeRange=CMTimeRange(start:clock(start),duration:clock(duration))
        guard reader.startReading() else {throw PlaybackError.failed}
        defer {reader.cancelReading()}
        let origin=Int64((Double(start)*Double(rate)/1e6).rounded())
        let n=Int(duration*Int64(rate)/1_000_000)
        var values=Array(repeating:Float.nan,count:n)
        while let sample=output.copyNextSampleBuffer() {
            try Task.checkCancellation()
            guard let block=CMSampleBufferGetDataBuffer(sample) else {throw PlaybackError.failed}
            let pts=CMSampleBufferGetPresentationTimeStamp(sample).seconds,count=CMSampleBufferGetNumSamples(sample)
            guard pts.isFinite,count>0,count<=rate*4,CMBlockBufferGetDataLength(block)==count*2 else {throw PlaybackError.failed}
            var data=Array(repeating:Int16(0),count:count)
            guard data.withUnsafeMutableBytes({CMBlockBufferCopyDataBytes(block,atOffset:0,dataLength:count*2,destination:$0.baseAddress!)})==kCMBlockBufferNoErr
            else {throw PlaybackError.failed}
            let base=Int64((pts*Double(rate)).rounded())-origin
            for i in 0..<count {
                let index=base+Int64(i)
                if index>=0,index<Int64(n) {values[Int(index)]=Float(Int16(littleEndian:data[i]))/32768}
            }
        }
        try await check()
        guard reader.status == .completed,values.filter({$0.isFinite}).count>=n*98/100 else {throw PlaybackError.unsupported}
        return values
    }

    static func comparePCM(_ a:[Float],_ b:[Float])->[String:Any] {
        guard a.count==b.count,a.count>=3200 else {return ["state":"insufficient"]}
        let pairs=zip(a,b).filter{$0.0.isFinite && $0.1.isFinite}
        guard pairs.count>=a.count*98/100 else {return ["state":"insufficient"]}
        let ea=sqrt(pairs.reduce(0.0){$0+Double($1.0*$1.0)}/Double(pairs.count))
        let eb=sqrt(pairs.reduce(0.0){$0+Double($1.1*$1.1)}/Double(pairs.count))
        if ea<0.002 {return ["state":eb<0.002 ? "silent":"mismatch"]}
        let ratio=Int(min(10,eb/ea)*1e6)
        // Search broadly at quarter-rate, then refine candidate peaks using
        // every 16kHz sample. A sub-millisecond phase shift is not missing
        // content; keep the actual measured lag and the same acceptance limits.
        func score(_ shift:Int,_ step:Int)->Double {
            var xy=0.0,xx=0.0,yy=0.0
            for i in stride(from:1280,to:a.count-1280,by:step) {
                let x=Double(a[i]),y=Double(b[i+shift])
                if x.isFinite && y.isFinite {xy+=x*y;xx+=x*x;yy+=y*y}
            }
            return xx>0 && yy>0 ? xy/sqrt(xx*yy):0
        }
        func better(_ x:(Int,Double),_ y:(Int,Double))->Bool {
            abs(x.1-y.1)<0.000001 ? abs(x.0)<abs(y.0) : x.1>y.1
        }
        let coarse=stride(from:-1280,through:1280,by:4).map{($0,score($0,4))}
        var centers=[0]
        for candidate in coarse.sorted(by:better) {
            if centers.allSatisfy({abs($0-candidate.0)>8}) {centers.append(candidate.0)}
            if centers.count>=12 {break}
        }
        var fine:[Int:Double]=[:]
        func refine(_ center:Int) {
            for lag in max(-1280,center-4)...min(1280,center+4) where fine[lag]==nil {
                fine[lag]=score(lag,1)
            }
        }
        for center in centers {refine(center)}
        guard let first=fine.map({($0.key,$0.value)}).sorted(by:better).first else {return ["state":"insufficient"]}
        // Refine the strongest distant coarse alternatives as well, so an
        // ambiguous periodic signal cannot gain confidence from coarse spacing.
        for candidate in coarse.filter({abs($0.0-first.0)>640}).sorted(by:better).prefix(8) {refine(candidate.0)}
        guard let peak=fine.map({($0.key,$0.value)}).sorted(by:better).first else {return ["state":"insufficient"]}
        let alternative=fine.filter{abs($0.key-peak.0)>640}.map{$0.value}.max() ?? 0
        let corr=Int(max(-1,min(1,peak.1))*1e6),margin=Int(max(0,min(2,peak.1-alternative))*1e6)
        let lag=Int((Double(peak.0)*1e6/Double(rate)).rounded())
        let state = corr<900_000 || abs(lag)>40_000 || ratio<500_000 || ratio>2_000_000 ? "mismatch" :
            (margin<10_000 ? "ambiguous":"matched")
        return ["state":state,"correlation_ppm":corr,"lag_us":lag,"rms_ratio_ppm":ratio,"peak_margin_ppm":margin]
    }

    static func observe(_ job:PlaybackJob,originals:[String:AVURLAsset],output:URL,
                        check:@escaping @MainActor () async throws->Void) async throws -> [String:Any] {
        let encoded=AVURLAsset(url:output)
        let width=job.width>=job.height ? 96:54,height=job.width>=job.height ? 54:96
        // Preserve the actual canvas ratio, including nonstandard personal outputs.
        let scale=min(Double(width)/Double(job.width),Double(height)/Double(job.height))
        let w=max(2,Int((Double(job.width)*scale).rounded())),h=max(2,Int((Double(job.height)*scale).rounded()))
        var rows:[[String:Any]]=[]
        let independent=job.dialogueSegments != nil
        let intervals=job.segments.map{($0,independent ? "picture":"coupled")}+(job.dialogueSegments ?? []).map{($0,"dialogue")}
        for (segment,role) in intervals {
            try await check()
            guard let source=originals[segment.assetID] else {throw PlaybackError.unavailable}
            var frames:[[String:Any]]=[]
            for numerator in role=="dialogue" ? []:[1,2,3] {
                let offset=segment.duration*Int64(numerator)/4
                try await check()
                let (a,at)=try await picture(source,segment.start+offset,width:w,height:h)
                try await check()
                let (b,bt)=try await picture(encoded,segment.offset+offset,width:w,height:h)
                var error=0
                for i in stride(from:0,to:a.count,by:4) {
                    for channel in 0..<3 { error += abs(Int(a[i+channel])-Int(b[i+channel])) }
                }
                let mae=Int(Double(error)*1e6/Double(w*h*3*255))
                frames.append(["offset_us":offset,"source_actual_us":at,"output_actual_us":bt,"rgb_mae_ppm":mae])
            }
            // Preserve the established half-interval window except for short
            // independent dialogue: use more of the exact interval, retaining
            // at least 20ms at each cut. Never relax the measurement threshold.
            var length=min(Int64(1_200_000),segment.duration/2)
            if role=="dialogue",length<240_000,segment.duration>=280_000 {
                length=min(400_000,segment.duration-40_000)
            }
            let offset=(segment.duration-length)/2
            var audio:[String:Any]=["state":"insufficient"]
            if role=="picture" || !job.preserveAudio {audio=["state":"removed"]}
            else if length>=240_000 {
                try await check()
                let a=try await pcm(source,start:segment.start+offset,duration:length,check:check)
                let b=try await pcm(encoded,start:segment.offset+offset,duration:length,check:check)
                if let a,let b {audio=comparePCM(a,b)}
                else if a==nil {audio=["state":b==nil || (b?.allSatisfy{!$0.isFinite || abs($0)<0.002} ?? false) ? "no_track":"mismatch"]}
                else {audio=["state":"mismatch"]}
            }
            audio["offset_us"]=offset;audio["duration_us"]=length
            var row:[String:Any]=["asset_id":segment.assetID,"revision":segment.revision,"source_start_us":segment.start,
                "timeline_start_us":segment.offset,"duration_us":segment.duration,"frames":frames,"audio":audio]
            if independent {row["role"]=role;if role=="picture" {row.removeValue(forKey:"audio")}}
            rows.append(row)
        }
        try await check()
        return ["schema_version":independent ? 2:1,"method":independent ? "native_independent_tracks_v2":"native_decoded_interval_samples_v1","segments":rows]
    }
}
