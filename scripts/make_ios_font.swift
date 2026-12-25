// The clock font for the iPhone widgets: assets/fonts/newsreader-latin-400-normal.woff2 as a plain .ttf, the same
// tables unpacked (iOS app bundles take .ttf). Newsreader is under the SIL Open Font License (assets/fonts/LICENSE-newsreader.txt).
//   swift scripts/make_ios_font.swift assets/fonts/newsreader-latin-400-normal.woff2 ios/Thursday/Widgets/Newsreader.ttf
import CoreText
import Foundation

let args = CommandLine.arguments
let descriptors = CTFontManagerCreateFontDescriptorsFromURL(URL(fileURLWithPath: args[1]) as CFURL) as! [CTFontDescriptor]
let font = CTFontCreateWithFontDescriptor(descriptors[0], 16, nil)
func be32(_ v: UInt32) -> Data { withUnsafeBytes(of: v.bigEndian) { Data($0) } }
func be16(_ v: Int) -> Data { withUnsafeBytes(of: UInt16(v).bigEndian) { Data($0) } }
func sum(_ d: Data) -> UInt32 {
    var total: UInt32 = 0
    for (i, b) in d.enumerated() { total &+= UInt32(b) << UInt32(24 - 8 * (i % 4)) }
    return total
}
let list = CTFontCopyAvailableTables(font, [])!  // the tags themselves, not objects
let tags = (0..<CFArrayGetCount(list)).map { UInt32(truncatingIfNeeded: Int(bitPattern: CFArrayGetValueAtIndex(list, $0))) }
var tables = tags.sorted().map { ($0, CTFontCopyTable(font, $0, [])! as Data) }
let headTag: UInt32 = 0x68656164
let head = tables.firstIndex { $0.0 == headTag }!
tables[head].1.replaceSubrange(8..<12, with: be32(0))
let n = tables.count, power = Int(log2(Double(n)))
var directory = be32(0x00010000) + be16(n) + be16(16 << power) + be16(power) + be16(16 * n - (16 << power))
var body = Data(), headAt = 0
for (tag, data) in tables {
    let at = 12 + 16 * n + body.count
    if tag == headTag { headAt = at }
    directory += be32(tag) + be32(sum(data)) + be32(UInt32(at)) + be32(UInt32(data.count))
    body += data + Data(count: (4 - data.count % 4) % 4)
}
var out = directory + body
out.replaceSubrange(headAt + 8..<headAt + 12, with: be32(0xB1B0AFBA &- sum(out)))
try! out.write(to: URL(fileURLWithPath: args[2]))
print(args[2], out.count, "bytes,", CTFontCopyPostScriptName(font))
