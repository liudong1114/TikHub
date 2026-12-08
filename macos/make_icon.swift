import Cocoa

guard CommandLine.arguments.count > 1 else {
    fputs("Usage: make_icon.swift <output_png_path> [artwork_png_path]\n", stderr)
    exit(1)
}

let outputPath = CommandLine.arguments[1]
let artPath = CommandLine.arguments.count > 2 ? CommandLine.arguments[2] : nil

let size = 1024
let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: size,
    pixelsHigh: size,
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
)!

NSGraphicsContext.saveGraphicsState()
let nsCtx = NSGraphicsContext(bitmapImageRep: rep)!
NSGraphicsContext.current = nsCtx
nsCtx.imageInterpolation = .high
let cg = nsCtx.cgContext

// Authentic Apple macOS squircle proportions inside 1024x1024 canvas
let squircleRect = NSRect(x: 100, y: 100, width: 824, height: 824)
let cornerRadius: CGFloat = 185
let squirclePath = NSBezierPath(roundedRect: squircleRect, xRadius: cornerRadius, yRadius: cornerRadius)

// Soft native macOS Dock drop shadow
NSGraphicsContext.saveGraphicsState()
let dockShadow = NSShadow()
dockShadow.shadowColor = NSColor(calibratedWhite: 0.0, alpha: 0.20)
dockShadow.shadowOffset = NSSize(width: 0, height: -12)
dockShadow.shadowBlurRadius = 28
dockShadow.set()
NSColor.white.setFill()
squirclePath.fill()
NSGraphicsContext.restoreGraphicsState()

// Clip inside squircle
NSGraphicsContext.saveGraphicsState()
squirclePath.addClip()

if let artPath = artPath,
   FileManager.default.fileExists(atPath: artPath),
   let artImage = NSImage(contentsOfFile: artPath) {
    let imgSize = artImage.size
    let scale = max(squircleRect.width / max(1, imgSize.width), squircleRect.height / max(1, imgSize.height))
    let drawW = imgSize.width * scale
    let drawH = imgSize.height * scale
    let drawRect = NSRect(
        x: squircleRect.midX - drawW * 0.5,
        y: squircleRect.midY - drawH * 0.5,
        width: drawW,
        height: drawH
    )
    artImage.draw(in: drawRect, from: .zero, operation: .sourceOver, fraction: 1.0)
} else {
    // Apple Liquid Glass Prism (Logo #1)
    let bg = NSGradient(
        starting: NSColor(calibratedRed: 1.0, green: 1.0, blue: 1.0, alpha: 1.0),
        ending: NSColor(calibratedRed: 0.935, green: 0.953, blue: 0.985, alpha: 1.0)
    )!
    bg.draw(in: squircleRect, angle: -90)

    let glow = NSGradient(
        starting: NSColor(calibratedRed: 0.22, green: 0.74, blue: 0.97, alpha: 0.12),
        ending: NSColor(calibratedRed: 0.22, green: 0.74, blue: 0.97, alpha: 0.0)
    )!
    glow.draw(
        fromCenter: NSPoint(x: 512, y: 530),
        radius: 0,
        toCenter: NSPoint(x: 512, y: 530),
        radius: 380,
        options: []
    )

    func drawGlassPetal(angleDeg: CGFloat, offset: CGPoint, c1: NSColor, c2: NSColor) {
        cg.saveGState()
        cg.translateBy(x: 512 + offset.x, y: 512 + offset.y)
        cg.rotate(by: angleDeg * .pi / 180.0)
        cg.setShadow(
            offset: CGSize(width: 0, height: -10),
            blur: 22,
            color: NSColor(calibratedWhite: 0, alpha: 0.10).cgColor
        )

        let petalRect = CGRect(x: -118, y: -195, width: 236, height: 390)
        let path = CGPath(roundedRect: petalRect, cornerWidth: 118, cornerHeight: 118, transform: nil)
        cg.beginTransparencyLayer(auxiliaryInfo: nil)
        cg.addPath(path)
        cg.clip()
        let grad = CGGradient(
            colorsSpace: CGColorSpaceCreateDeviceRGB(),
            colors: [c1.cgColor, c2.cgColor] as CFArray,
            locations: [0.0, 1.0]
        )!
        cg.drawLinearGradient(grad, start: CGPoint(x: 0, y: 195), end: CGPoint(x: 0, y: -195), options: [])
        cg.endTransparencyLayer()

        // Specular glass edge highlight
        cg.addPath(path)
        cg.setStrokeColor(NSColor(calibratedWhite: 1.0, alpha: 0.55).cgColor)
        cg.setLineWidth(3)
        cg.strokePath()
        cg.restoreGState()
    }

    drawGlassPetal(
        angleDeg: -28,
        offset: CGPoint(x: -58, y: -12),
        c1: NSColor(calibratedRed: 0.25, green: 0.80, blue: 1.0, alpha: 0.72),
        c2: NSColor(calibratedRed: 0.04, green: 0.50, blue: 0.98, alpha: 0.78)
    )
    drawGlassPetal(
        angleDeg: 28,
        offset: CGPoint(x: 58, y: -12),
        c1: NSColor(calibratedRed: 1.0, green: 0.44, blue: 0.62, alpha: 0.70),
        c2: NSColor(calibratedRed: 0.96, green: 0.20, blue: 0.48, alpha: 0.76)
    )
    drawGlassPetal(
        angleDeg: 0,
        offset: CGPoint(x: 0, y: 28),
        c1: NSColor(calibratedRed: 0.34, green: 0.94, blue: 0.75, alpha: 0.68),
        c2: NSColor(calibratedRed: 0.08, green: 0.74, blue: 0.62, alpha: 0.74)
    )
}

NSGraphicsContext.restoreGraphicsState()

// Crisp Apple hairline squircle rim
NSGraphicsContext.saveGraphicsState()
let rimRect = squircleRect.insetBy(dx: 1.5, dy: 1.5)
let rimPath = NSBezierPath(roundedRect: rimRect, xRadius: cornerRadius - 1.5, yRadius: cornerRadius - 1.5)
NSColor(calibratedWhite: 0.0, alpha: 0.07).setStroke()
rimPath.lineWidth = 3
rimPath.stroke()
NSGraphicsContext.restoreGraphicsState()

NSGraphicsContext.restoreGraphicsState()

let pngData = rep.representation(using: .png, properties: [:])!
try pngData.write(to: URL(fileURLWithPath: outputPath))
