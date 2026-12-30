// Local diagnostic only: measures AVFoundation decoded output, not display.
import AVFoundation
import Foundation
import QuartzCore

private func ms(_ from: UInt64) -> Double {
    Double(DispatchTime.now().uptimeNanoseconds - from) / 1_000_000
}

@main struct NativeFrameProbe {
    static func main() {
        guard CommandLine.arguments.count == 2 else { exit(2) }
        let url = URL(fileURLWithPath: CommandLine.arguments[1]).standardizedFileURL
        guard url.isFileURL,
              let size = try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? NSNumber,
              size.int64Value > 0, size.int64Value <= 8 * 1024 * 1024 else { exit(2) }
        let item = AVPlayerItem(url: url)
        let output = AVPlayerItemVideoOutput(pixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA
        ])
        item.add(output)
        let player = AVPlayer(playerItem: item)
        let start = DispatchTime.now().uptimeNanoseconds
        var first: Double?
        var seeking: UInt64?
        var seekReady = false
        var timer: Timer?
        timer = Timer.scheduledTimer(withTimeInterval: 0.01, repeats: true) { _ in
            if ms(start) > 15000 { player.pause(); exit(3) }
            let time = output.itemTime(forHostTime: CACurrentMediaTime())
            guard output.hasNewPixelBuffer(forItemTime: time),
                  let pixels = output.copyPixelBuffer(forItemTime: time, itemTimeForDisplay: nil)
            else { return }
            if first == nil {
                first = ms(start)
                seeking = DispatchTime.now().uptimeNanoseconds
                player.pause()
                player.seek(to: .zero, toleranceBefore: .zero, toleranceAfter: .zero) { ok in
                    if ok { seekReady = true; player.play() }
                }
            } else if seekReady, let seeking {
                let result: [String: Any] = [
                    "first_decoded_frame_ms": first!,
                    "seek_to_decoded_frame_ms": ms(seeking),
                    "width": CVPixelBufferGetWidth(pixels),
                    "height": CVPixelBufferGetHeight(pixels),
                    "measurement": "AVPlayerItemVideoOutput; not presentation"
                ]
                if let data = try? JSONSerialization.data(withJSONObject: result),
                   let text = String(data: data, encoding: .utf8) { print(text) }
                player.pause(); timer?.invalidate(); exit(0)
            }
        }
        player.play()
        RunLoop.main.run()
    }
}
