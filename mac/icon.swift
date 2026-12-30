// Draws the app icon (the extension's white check on blue) at every size: swift icon.swift OUT.iconset
import AppKit

let out = URL(fileURLWithPath: CommandLine.arguments[1])
try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let px = size * scale, s = CGFloat(px) / 1024
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8, samplesPerPixel: 4,
                                   hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        let tile = NSBezierPath(roundedRect: NSRect(x: 100 * s, y: 100 * s, width: 824 * s, height: 824 * s), xRadius: 185 * s, yRadius: 185 * s)
        NSGradient(starting: NSColor(red: 0.29, green: 0.49, blue: 0.96, alpha: 1),
                   ending: NSColor(red: 0.11, green: 0.31, blue: 0.80, alpha: 1))!.draw(in: tile, angle: -90)
        let check = NSBezierPath()
        check.move(to: NSPoint(x: 320 * s, y: 510 * s))
        check.line(to: NSPoint(x: 455 * s, y: 375 * s))
        check.line(to: NSPoint(x: 710 * s, y: 655 * s))
        check.lineWidth = 92 * s
        check.lineCapStyle = .round
        check.lineJoinStyle = .round
        NSColor.white.setStroke()
        check.stroke()
        let name = "icon_\(size)x\(size)\(scale == 2 ? "@2x" : "").png"
        try rep.representation(using: .png, properties: [:])!.write(to: out.appendingPathComponent(name))
    }
}
