#!/bin/sh
# Render the iPhone app's dark and tinted icons from assets/icons/icon-dark.svg and icon-tinted.svg.
# macOS only: draws with AppKit (qlmanage would put white behind the dark one, which must stay transparent).
set -e
cd "$(dirname "$0")/.."
swift - assets/icons ios/Thursday/Thursday/Assets.xcassets/AppIcon.appiconset <<'SWIFT'
import AppKit
func canvas(_ space: CFString, _ info: CGImageAlphaInfo) -> CGContext {
    CGContext(data: nil, width: 1024, height: 1024, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: space)!, bitmapInfo: info.rawValue)!
}
let whole = CGRect(x: 0, y: 0, width: 1024, height: 1024)
for name in ["dark", "tinted"] {
    let color = canvas(CGColorSpace.sRGB, .premultipliedLast)
    NSGraphicsContext.current = NSGraphicsContext(cgContext: color, flipped: false)
    NSImage(contentsOfFile: "\(CommandLine.arguments[1])/icon-\(name).svg")!.draw(in: whole)
    var image = color.makeImage()!
    if name == "tinted" {  // grey and opaque; an SVG drawn straight into a grey canvas comes out black
        let grey = canvas(CGColorSpace.genericGrayGamma2_2, .none)
        grey.draw(image, in: whole)
        image = grey.makeImage()!
    }
    let out = "\(CommandLine.arguments[2])/icon-1024-\(name).png"
    try! NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
    print("wrote", out)
}
SWIFT
