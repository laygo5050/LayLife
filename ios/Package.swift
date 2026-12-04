// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "LayLifeCore",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "LayLifeCore", targets: ["LayLifeCore"])],
    targets: [
        .target(name: "LayLifeCore"),
        .testTarget(name: "LayLifeCoreTests", dependencies: ["LayLifeCore"])
    ]
)
