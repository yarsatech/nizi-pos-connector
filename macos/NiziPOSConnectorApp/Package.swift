// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "NiziPOSConnectorApp",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .executable(name: "NiziPOSConnector", targets: ["NiziPOSConnector"])
    ],
    targets: [
        .executableTarget(
            name: "NiziPOSConnector",
            path: "Sources"
        )
    ]
)
