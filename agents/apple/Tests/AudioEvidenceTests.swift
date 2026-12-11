import Foundation
import AVFoundation
import XCTest
import AppleMediaCore

// Standalone native DSP test; synthetic signal, no Photos permission required.
final class AudioEvidenceTests: XCTestCase {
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
