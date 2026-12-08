import AppKit
import Foundation

// Normal termination only; exact installed bundle identity and bounded wait.
guard CommandLine.arguments.count == 2 else { exit(2) }
let target = URL(fileURLWithPath: CommandLine.arguments[1]).resolvingSymlinksInPath().standardizedFileURL
func matching() -> [NSRunningApplication] {
    NSRunningApplication.runningApplications(withBundleIdentifier: "dev.cdaprod.companion.photosprobe").filter {
        !$0.isTerminated && $0.bundleURL?.resolvingSymlinksInPath().standardizedFileURL == target
    }
}
for app in matching() {
    guard app.terminate() else {
        fputs("Agent refused normal termination; installed bundle unchanged.\n", stderr)
        exit(3)
    }
}
let deadline = Date().addingTimeInterval(90)
while !matching().isEmpty && Date() < deadline {
    RunLoop.current.run(until: Date().addingTimeInterval(0.25))
}
guard matching().isEmpty else {
    fputs("Agent did not quit before the deadline; installed bundle unchanged.\n", stderr)
    exit(4)
}
