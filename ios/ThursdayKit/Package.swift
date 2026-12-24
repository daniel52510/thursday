// swift-tools-version: 6.0
// ThursdayKit: everything the THURSDAY iPhone app does that isn't a screen: pairing, the voice socket's protocol,
// audio framing, the voice session's rules, the wake word's decision. It builds and checks on the Mac without Xcode
// (`swift run ThursdayKitChecks`); the app (ios/Thursday) links it unchanged.
import PackageDescription

let package = Package(
    name: "ThursdayKit",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [.library(name: "ThursdayKit", targets: ["ThursdayKit"])],
    targets: [
        .target(name: "ThursdayKit"),
        .executableTarget(name: "ThursdayKitChecks", dependencies: ["ThursdayKit"]),
    ]
)
