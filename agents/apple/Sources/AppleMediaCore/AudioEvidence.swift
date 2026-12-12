import Foundation
import AVFoundation
import CoreMedia
import AudioToolbox
import SoundAnalysis
import Speech

/// Normalize small timestamp gaps without inventing spoken content.
/// Reject substantial discontinuities or insufficient measured coverage.
struct AudioPCMWindow {
    private let origin:Int64
    private let expected:Int
    private let rate=16_000
    private(set) var samples:[Float]=[]
    private(set) var observed=0
    private(set) var invalid=false
    init(start:Int64,end:Int64) {
        origin=Int64((Double(start)*16_000/1_000_000).rounded())
        expected=Int((end-start)*16_000/1_000_000)
        samples.reserveCapacity(max(0,min(expected,480_000)))
    }
    mutating func append(index:Int64,value:Float) {
        guard !invalid else {return}
        let relative=index-origin
        guard relative>=0,relative<Int64(expected) else {return}
        let gap=relative-Int64(samples.count)
        if gap<0 {return} // Overlapping decoder output, not additional time.
        if gap>Int64(rate/10) {invalid=true;return} // Do not fill long missing passages.
        if gap>0 {samples.append(contentsOf:repeatElement(Float(0),count:Int(gap)))}
        samples.append(value)
        observed+=1
    }
    var ready:Bool {
        !invalid && samples.count>=rate && observed>=expected*4/5
    }
    func measuredEnd(start:Int64,end:Int64)->Int64 {
        min(end,start+Int64(samples.count)*1_000_000/Int64(rate))
    }
}

/// Bounded PCM signal observations, not semantic sound labels.
public enum AudioEvidence {
    private static let rate = 16_000
    private static let coefficients = [125.0,250,500,750,1000,1500,2500,3500].map {2*cos(2*Double.pi*$0/16000)}
    // Three bounded octaves, C3 to B5. Pitch-class candidates only; not a
    // calibrated key, harmony, melody or music-continuity observation.
    private static let pitchCoefficients = (0..<36).map {
        2*cos(2*Double.pi*130.81278265*pow(2,Double($0)/12)/4000)
    }
    private struct Bin {
        var count=0, crossings=0
        var sum=0.0, previous=0.0
        var q1=Array(repeating:0.0,count:8), q2=Array(repeating:0.0,count:8)
        var pitchQ1=Array(repeating:0.0,count:36),pitchQ2=Array(repeating:0.0,count:36)
        var onsetEnergy=0.0,onsetSamples=0
        var energyWindows:[Double]=[]
        mutating func append(_ x:Double) {
            sum+=x*x
            if count>0 && (x>=0) != (previous>=0) {crossings+=1}
            previous=x;count+=1
            onsetEnergy+=x*x;onsetSamples+=1
            if onsetSamples==1_600 {
                energyWindows.append(sqrt(onsetEnergy/Double(onsetSamples)))
                onsetEnergy=0;onsetSamples=0
            }
            for i in 0..<8 {
                let q=x+AudioEvidence.coefficients[i]*q1[i]-q2[i]
                q2[i]=q1[i];q1[i]=q
            }
            // 4 kHz downsampling is sufficient below 1 kHz (Nyquist 2 kHz).
            // Avoid 36 oscillators at every 16 kHz PCM sample; keep the
            // 30-second native worker within its existing execution budget.
            if count%4==0 {
                for i in 0..<36 {
                    let q=x+AudioEvidence.pitchCoefficients[i]*pitchQ1[i]-pitchQ2[i]
                    pitchQ2[i]=pitchQ1[i];pitchQ1[i]=q
                }
            }
        }
        func result(_ left:Int64,_ right:Int64)->[String:Any] {
            var power:[Double]=[]
            for i in 0..<8 {
                let a=q1[i],b=q2[i],c=AudioEvidence.coefficients[i]
                let energy=a*a+b*b-c*a*b
                power.append(max(0.0,energy))
            }
            let total=power.reduce(0,+)
            var chroma=Array(repeating:0.0,count:12)
            for i in 0..<36 {
                let a=pitchQ1[i],b=pitchQ2[i],c=AudioEvidence.pitchCoefficients[i]
                chroma[i%12]+=max(0,a*a+b*b-c*a*b)
            }
            let chromaTotal=chroma.reduce(0,+)
            let chromaNormalized=chromaTotal>1e-9 ? chroma.map{$0/chromaTotal}:[]
            var levels=energyWindows
            if onsetSamples>0 {levels.append(sqrt(onsetEnergy/Double(onsetSamples)))}
            let peaks=levels.enumerated().map { index,level -> Double in
                guard index>0 else{return 0}
                let baseline=levels[index-1]
                return min(1,max(0,(level-baseline)/max(0.0001,level+baseline)))
            }
            var result:[String:Any]=["start_us":left,"end_us":right,
                "rms":min(1,sqrt(sum/Double(max(1,count)))),
                "zero_crossing":Double(crossings)/Double(max(1,count)),
                "bands":power.map {total>1e-12 ? min(1,$0/total):0},
                "energy_onset":peaks]
            if chromaNormalized.count==12 && (chromaNormalized.max() ?? 0)>=0.16 &&
               sqrt(sum/Double(max(1,count)))>=0.015 {
                result["chroma"]=chromaNormalized
            }
            return result
        }
    }
    public static func analyze(_ asset:AVAsset,start:Int64,end:Int64,classify:Bool=false,speech:Bool=false) async throws -> [String:Any] {
        try Task.checkCancellation()
        guard start>=0,end>start,end-start<=30_000_000 else {throw NSError(domain:"Companion.Audio",code:1)}
        let tracks=try await asset.loadTracks(withMediaType:.audio)
        try Task.checkCancellation()
        guard let track=tracks.first else {return ["state":"no_track"]}
        let reader=try AVAssetReader(asset:asset)
        let output=AVAssetReaderTrackOutput(track:track,outputSettings:[
            AVFormatIDKey:kAudioFormatLinearPCM,AVSampleRateKey:rate,AVNumberOfChannelsKey:1,
            AVLinearPCMBitDepthKey:16,AVLinearPCMIsFloatKey:false,AVLinearPCMIsBigEndianKey:false,
            AVLinearPCMIsNonInterleaved:false])
        output.alwaysCopiesSampleData=false
        guard reader.canAdd(output) else {throw NSError(domain:"Companion.Audio",code:2)}
        reader.add(output)
        reader.timeRange=CMTimeRange(start:CMTime(value:start,timescale:1_000_000),duration:CMTime(value:end-start,timescale:1_000_000))
        guard reader.startReading() else {throw reader.error ?? NSError(domain:"Companion.Audio",code:3)}
        defer {reader.cancelReading()}
        let deadline=ContinuousClock.now.advanced(by:.seconds(20))
        var bins:[Int64:Bin]=[:]
        var lastSample:Int64 = -1
        var pcmForAnalysis:AudioPCMWindow? = (classify || speech) ? AudioPCMWindow(start:start,end:end) : nil
        while let sample=output.copyNextSampleBuffer() {
            try Task.checkCancellation()
            guard ContinuousClock.now<deadline else {throw NSError(domain:"Companion.Audio",code:4)}
            guard let block=CMSampleBufferGetDataBuffer(sample) else {continue}
            let pts=CMSampleBufferGetPresentationTimeStamp(sample).seconds
            guard pts.isFinite else {throw NSError(domain:"Companion.Audio",code:5)}
            let count=CMSampleBufferGetNumSamples(sample)
            guard count>0,count<=rate*4,CMBlockBufferGetDataLength(block)==count*2 else {throw NSError(domain:"Companion.Audio",code:6)}
            var pcm=Array(repeating:Int16(0),count:count)
            let result=pcm.withUnsafeMutableBytes { bytes in
                CMBlockBufferCopyDataBytes(block,atOffset:0,dataLength:count*2,destination:bytes.baseAddress!)
            }
            guard result==kCMBlockBufferNoErr else {throw NSError(domain:"Companion.Audio",code:7)}
            let base=Int64((pts*Double(rate)).rounded())
            for i in 0..<count {
                let index=base+Int64(i),us=index*1_000_000/Int64(rate)
                guard us>=start,us<end,index>lastSample else {continue}
                pcmForAnalysis?.append(index:index,value:Float(Int16(littleEndian:pcm[i]))/32768)
                lastSample=index
                bins[(us-start)/1_000_000,default:Bin()].append(Double(Int16(littleEndian:pcm[i]))/32768)
            }
        }
        guard reader.status == .completed,!bins.isEmpty else {throw reader.error ?? NSError(domain:"Companion.Audio",code:8)}
        let result=bins.keys.sorted().compactMap { key -> [String:Any]? in
            let left=start+key*1_000_000,right=min(end,left+1_000_000)
            guard let value=bins[key],Double(value.count)>=0.8*Double(right-left)*Double(rate)/1_000_000 else {return nil}
            return value.result(left,right)
        }
        guard !result.isEmpty else {return ["state":"unavailable"]}
        var receipt:[String:Any]=["state":"completed","sample_rate":rate,"bins":result]
        if let window=pcmForAnalysis {
            if window.ready {
                if classify {
                    let labels=await classifyPCM(window.samples,start:start,end:window.measuredEnd(start:start,end:end))
                    try Task.checkCancellation()
                    receipt["classifications"]=labels
                    receipt["classification_state"]=labels.isEmpty ? "unavailable":"completed"
                }
                if speech {
                    // A classifier outage or low speech confidence must not prevent
                    // an independently authorized on-device recognition attempt.
                    try Task.checkCancellation()
                    let recognized=await recognize(window.samples,offset:start,end:window.measuredEnd(start:start,end:end))
                    try Task.checkCancellation()
                    receipt["speech_state"]=recognized.0;receipt["words"]=recognized.1
                    if recognized.0=="unavailable" {receipt["failure_reason"]="recognizer_unavailable"}
                    if recognized.0=="completed",recognized.1.isEmpty,
                       let labels=receipt["classifications"] as? [[String:Any]],
                       labels.contains(where:{ ($0["label"] as? String)=="speech" &&
                           ($0["confidence"] as? Double ?? 0)>=0.6 }) {
                        receipt["failure_reason"]="speech_detected_no_words"
                    }
                }
            } else {
                if classify {receipt["classification_state"]="unavailable"}
                if speech {receipt["speech_state"]="unavailable"}
                receipt["failure_reason"]=window.invalid ? "pcm_discontinuous":"pcm_coverage_insufficient"
            }
        }
        return receipt
    }

    static func speechWindow(_ labels:[[String:Any]],start:Int64,end:Int64)->(Int64,Int64)? {
        guard start>=0,end>start,end-start<=30_000_000 else {return nil}
        let candidates=labels.compactMap { label -> (Int64,Int64)? in
            let name=(label["label"] as? String ?? "").lowercased()
            guard ["speech","conversation","narration","speaking"].contains(name),
                  let confidence=label["confidence"] as? Double,confidence.isFinite,confidence>=0.6,
                  let left=label["start_us"] as? Int64,let right=label["end_us"] as? Int64,
                  start<=left,left<right,right<=end else {return nil}
            return (left,right)
        }
        guard let left=candidates.map({$0.0}).min(),let right=candidates.map({$0.1}).max() else {return nil}
        return (left,min(end,right+min(1_000_000,end-right)))
    }

    private static func buffer(_ pcm:[Float])->AVAudioPCMBuffer? {
        guard let format=AVAudioFormat(commonFormat:.pcmFormatFloat32,sampleRate:Double(rate),channels:1,interleaved:false),
              let b=AVAudioPCMBuffer(pcmFormat:format,frameCapacity:AVAudioFrameCount(pcm.count)),
              let channel=b.floatChannelData?[0] else {return nil}
        b.frameLength=AVAudioFrameCount(pcm.count)
        pcm.withUnsafeBufferPointer { if let base=$0.baseAddress {channel.update(from:base,count:pcm.count)} }
        return b
    }
    private final class SoundCollector:NSObject,SNResultsObserving {
        private let lock=NSLock()
        private var done=false
        private var rows:[[String:Any]]=[]
        let start:Int64,end:Int64
        init(start:Int64,end:Int64){self.start=start;self.end=end}
        func request(_ request:SNRequest,didProduce result:SNResult) {
            guard let classification=result as? SNClassificationResult else {return}
            let left=classification.timeRange.start.seconds,right=classification.timeRange.end.seconds
            guard left.isFinite,right.isFinite else {return}
            let a=max(start,start+Int64((left*1_000_000).rounded())),b=min(end,start+Int64((right*1_000_000).rounded()))
            guard a<b else {return}
            lock.lock();defer{lock.unlock()}
            if done{return}
            for label in classification.classifications.prefix(2) where label.confidence>=0.55 && rows.count<64 {
                rows.append(["start_us":a,"end_us":b,"label":label.identifier,"confidence":label.confidence])
            }
        }
        func request(_ request:SNRequest,didFailWithError error:Error){lock.lock();done=true;rows=[];lock.unlock()}
        func requestDidComplete(_ request:SNRequest){lock.lock();done=true;lock.unlock()}
        func snapshot()->(Bool,[[String:Any]]){lock.lock();defer{lock.unlock()};return(done,rows)}
    }
    private static func classifyPCM(_ pcm:[Float],start:Int64,end:Int64) async -> [[String:Any]] {
        guard !Task.isCancelled,let b=buffer(pcm) else {return []}
        let observer=SoundCollector(start:start,end:end)
        do {
            let request=try SNClassifySoundRequest(classifierIdentifier:.version1)
            request.overlapFactor=0
            let analyzer=SNAudioStreamAnalyzer(format:b.format)
            try analyzer.add(request,withObserver:observer)
            analyzer.analyze(b,atAudioFramePosition:0)
            analyzer.completeAnalysis()
            let deadline=ContinuousClock.now.advanced(by:.seconds(10))
            while !Task.isCancelled && ContinuousClock.now<deadline {
                let (done,rows)=observer.snapshot()
                if done {return rows}
                try? await Task.sleep(nanoseconds:100_000_000)
            }
            analyzer.removeAllRequests()
        } catch {}
        return []
    }
    private final class SpeechCollector {
        let lock=NSLock()
        var value:(String,[[String:Any]])?
        func finish(_ v:(String,[[String:Any]])){lock.lock();defer{lock.unlock()};if value==nil{value=v}}
        func snapshot()->(String,[[String:Any]])?{lock.lock();defer{lock.unlock()};return value}
    }
    static func speechChunkRanges(_ count:Int)->[Range<Int>] {
        guard count>0,count<=rate*30 else {return []}
        return stride(from:0,to:count,by:rate).map { $0..<min(count,$0+rate) }
    }
    private static func recognize(_ pcm:[Float],offset:Int64,end:Int64) async -> (String,[[String:Any]]) {
        guard !Task.isCancelled else {return ("failed",[])}
        guard SFSpeechRecognizer.authorizationStatus() == .authorized else {return ("not_authorized",[])}
        guard let recognizer=SFSpeechRecognizer(locale:Locale(identifier:"en-US")),
              recognizer.supportsOnDeviceRecognition,recognizer.isAvailable,
              !speechChunkRanges(pcm.count).isEmpty else {return ("unavailable",[])}
        let request=SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition=true;request.shouldReportPartialResults=false
        let collector=SpeechCollector()
        guard !Task.isCancelled else {return ("failed",[])}
        let task=recognizer.recognitionTask(with:request) {result,error in
            if let result,result.isFinal {
                var words:[[String:Any]]=[]
                var previous=offset
                for segment in result.bestTranscription.segments.prefix(256) {
                    let a=offset+Int64((segment.timestamp*1_000_000).rounded())
                    let z=min(end,offset+Int64(((segment.timestamp+segment.duration)*1_000_000).rounded()))
                    if a>=previous,z>a,!segment.substring.isEmpty {words.append(["start_us":a,"end_us":z,"text":segment.substring]);previous=z}
                }
                collector.finish(("completed",words))
            } else if error != nil {collector.finish(("failed",[]))}
        }
        defer{task.cancel()}
        // The legacy macOS recognizer is optimized for streaming PCM buffers.
        // Feed bounded one-second buffers in order rather than a single 30s block.
        // No microphone, remote service or new file is involved.
        for span in speechChunkRanges(pcm.count) {
            guard !Task.isCancelled,let chunk=buffer(Array(pcm[span])) else {return ("failed",[])}
            request.append(chunk)
        }
        request.endAudio()
        let deadline=ContinuousClock.now.advanced(by:.seconds(20))
        while !Task.isCancelled && ContinuousClock.now<deadline {
            if let value=collector.snapshot(){return value}
            try? await Task.sleep(nanoseconds:100_000_000)
        }
        return ("failed",[])
    }
}
