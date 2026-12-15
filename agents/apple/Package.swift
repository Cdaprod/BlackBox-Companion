// swift-tools-version: 5.9
import PackageDescription
let package = Package(name: "CompanionAppleMedia", platforms: [.macOS("15.0"), .iOS(.v16)], products: [
    .library(name: "AppleMediaCore", targets: ["AppleMediaCore"]),
    .executable(name: "CompanionPhotosProbe", targets: ["AppleMediaAgent"])
], targets: [.target(name: "AppleMediaCore"), .executableTarget(name: "AppleMediaAgent", dependencies: ["AppleMediaCore"]),
             .testTarget(name: "AudioEvidenceTests", dependencies: ["AppleMediaCore"],path: "Tests",sources: ["AudioEvidenceTests.swift", "CompositionEncodingTests.swift"])])
