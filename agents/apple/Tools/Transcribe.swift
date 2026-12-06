// Standalone on-device Speech adapter. No permission prompts, network fallback or Photos access.
import Foundation
import Speech

func emit(_ value: [String: Any], code: Int32 = 0) -> Never {
    let data = try! JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data([10]))
    exit(code)
}
let locale = Locale(identifier: ProcessInfo.processInfo.environment["COMPANION_SPEECH_LOCALE"] ?? "en-US")
guard let recognizer = SFSpeechRecognizer(locale: locale) else { emit(["state":"unsupported_locale"], code: 2) }
let status = SFSpeechRecognizer.authorizationStatus()
let names: [SFSpeechRecognizerAuthorizationStatus: String] = [.authorized:"authorized", .denied:"denied", .restricted:"restricted", .notDetermined:"not_requested"]
if CommandLine.arguments.count == 2 && CommandLine.arguments[1] == "--status" {
    emit(["authorization":names[status] ?? "unknown", "on_device_supported":recognizer.supportsOnDeviceRecognition, "available":recognizer.isAvailable, "cloud_fallback":false])
}
guard status == .authorized else { emit(["state":"authorization_required", "authorization":names[status] ?? "unknown"], code: 3) }
guard recognizer.supportsOnDeviceRecognition, recognizer.isAvailable else { emit(["state":"on_device_recognizer_unavailable", "cloud_fallback":false], code: 4) }
guard CommandLine.arguments.count == 2 else { emit(["state":"invalid_arguments"], code: 2) }
let url = URL(fileURLWithPath: CommandLine.arguments[1]).standardizedFileURL
guard url.isFileURL, FileManager.default.isReadableFile(atPath: url.path) else { emit(["state":"source_unavailable"], code: 2) }
let request = SFSpeechURLRecognitionRequest(url: url)
request.requiresOnDeviceRecognition = true
request.shouldReportPartialResults = false
request.taskHint = .dictation
var finished = false
let task = recognizer.recognitionTask(with: request) { result, error in
    if let result, result.isFinal {
        let words = result.bestTranscription.segments.map { word -> [String:Any] in
            ["start_us":Int64((word.timestamp * 1_000_000).rounded()), "end_us":Int64(((word.timestamp + word.duration) * 1_000_000).rounded()), "text":word.substring]
        }
        emit(["state":"completed", "text":result.bestTranscription.formattedString, "words":words, "engine":"apple_speech_on_device", "locale":locale.identifier, "operator_verified":false, "cloud_used":false])
    }
    if let error { emit(["state":"failed", "error":String(describing:error)], code: 5) }
}
let deadline = Date().addingTimeInterval(120)
while !finished && Date() < deadline { RunLoop.current.run(until: Date().addingTimeInterval(0.1)) }
task.cancel()
emit(["state":"deadline_exceeded"], code: 6)
