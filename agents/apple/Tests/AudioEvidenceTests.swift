import Foundation
import AVFoundation
import XCTest
@testable import AppleMediaCore

// Standalone native DSP test; synthetic signal, no Photos permission required.
final class AudioEvidenceTests: XCTestCase {
    func testSpeechPCMChunkRangesAreBoundedOrderedAndComplete() {
        XCTAssertTrue(AudioEvidence.speechChunkRanges(0).isEmpty)
        XCTAssertEqual(AudioEvidence.speechChunkRanges(16_001),[0..<16_000,16_000..<16_001])
        XCTAssertEqual(AudioEvidence.speechChunkRanges(32_000),[0..<16_000,16_000..<32_000])
        let ranges=AudioEvidence.speechChunkRanges(479_999)
        XCTAssertEqual(ranges.count,30)
        XCTAssertEqual(ranges.first,0..<16_000)
        XCTAssertEqual(ranges.last,464_000..<479_999)
        XCTAssertTrue(AudioEvidence.speechChunkRanges(480_001).isEmpty)
    }
    func testTimestampedPCMAllowsSmallDecodeGapWithoutInventingSpeech() {
        var window=AudioPCMWindow(start:0,end:2_000_000)
        for index in 0..<16_000 {window.append(index:Int64(index),value:0.5)}
        for index in 16_200..<32_000 {window.append(index:Int64(index),value:0.25)}
        XCTAssertTrue(window.ready)
        XCTAssertEqual(window.observed,31_800)
        XCTAssertEqual(window.samples.count,32_000)
        XCTAssertEqual(window.samples[16_100],0)
        XCTAssertEqual(window.samples[16_200],0.25)
        XCTAssertEqual(window.measuredEnd(start:0,end:2_000_000),2_000_000)
    }
    func testTimestampedPCMRejectsLargeGapsAndSparseEvidence() {
        var discontinuous=AudioPCMWindow(start:0,end:2_000_000)
        for index in 0..<16_000 {discontinuous.append(index:Int64(index),value:0.5)}
        discontinuous.append(index:20_000,value:0.5)
        XCTAssertTrue(discontinuous.invalid)
        XCTAssertFalse(discontinuous.ready)
        var sparse=AudioPCMWindow(start:0,end:2_000_000)
        for index in 0..<16_100 {sparse.append(index:Int64(index),value:0.5)}
        XCTAssertFalse(sparse.ready)
    }
    func testTimestampedPCMDeduplicatesOverlappingDecoderSamples() {
        var window=AudioPCMWindow(start:1_000_000,end:2_000_000)
        for index in 16_000..<32_000 {window.append(index:Int64(index),value:0.3)}
        for index in 20_000..<24_000 {window.append(index:Int64(index),value:0.9)}
        XCTAssertTrue(window.ready)
        XCTAssertEqual(window.observed,16_000)
        XCTAssertEqual(window.samples.count,16_000)
    }
    func testSpeechWindowRetainsSeparatedPassagesWithinLease() {
        let labels:[[String:Any]]=[
            ["label":"speech","confidence":0.98,"start_us":Int64(1_000_000),"end_us":Int64(3_000_000)],
            ["label":"conversation","confidence":0.7,"start_us":Int64(21_000_000),"end_us":Int64(29_500_000)],
            ["label":"music","confidence":0.99,"start_us":Int64(0),"end_us":Int64(30_000_000)],
            ["label":"speech","confidence":0.99,"start_us":Int64(30_000_000),"end_us":Int64(35_000_000)]]
        let window=AudioEvidence.speechWindow(labels,start:0,end:30_000_000)
        XCTAssertEqual(window?.0,1_000_000)
        XCTAssertEqual(window?.1,30_000_000)
        XCTAssertNil(AudioEvidence.speechWindow([],start:0,end:30_000_000))
    }
    func testTimestampedPCM() async throws {
        let url=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString+".wav")
        defer {try? FileManager.default.removeItem(at:url)}
        let rate=16000.0
        let format=AVAudioFormat(commonFormat:.pcmFormatInt16,sampleRate:rate,channels:1,interleaved:true)!
        let audio=AVAudioPCMBuffer(pcmFormat:format,frameCapacity:32000)!
        audio.frameLength=32000
        for i in 0..<32000 {
            let f=i<16000 ? 500.0 : 750.0
            audio.int16ChannelData![0][i]=Int16(8192*sin(2*Double.pi*f*Double(i)/rate))
        }
        do {
            let file=try AVAudioFile(forWriting:url,settings:format.settings,commonFormat:.pcmFormatInt16,interleaved:true)
            try file.write(from:audio)
        }
        let t=ContinuousClock.now
        let result=try await AudioEvidence.analyze(AVURLAsset(url:url),start:0,end:2_000_000)
        guard let bins=result["bins"] as? [[String:Any]],bins.count==2 else {fatalError("Missing expected audio observations")}
        for (i,bin) in bins.enumerated() {
            let bands=bin["bands"] as! [Double]
            XCTAssertGreaterThan(bands[i+2],0.95)
            let rms=bin["rms"] as! Double
            XCTAssertLessThan(abs(rms-0.1768),0.01)
        }
        print("Native PCM fixture: two timestamped bins, dominant-frequency and RMS checks passed. Wall time: \(t.duration(to:.now))")
    }
}
