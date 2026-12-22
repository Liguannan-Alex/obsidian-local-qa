#!/bin/bash
set -euo pipefail
if [[ $# -gt 1 ]]; then echo "Usage: bash scripts/build-mac.sh [output-directory]" >&2; exit 2; fi
repo="$(cd "$(dirname "$0")/.." && pwd -P)"
out="${1:-}"
if [[ -z "$out" ]]; then out="$repo/build"; fi
mkdir -p "$out"
out="$(cd "$out" && pwd -P)"
bundle="$out/笔记问答.app"
dir="$bundle/Contents"
cache="$out/swiftcache"
if [[ -n "${PYTHON_BIN:-}" ]]; then
    candidates=("$PYTHON_BIN")
else
    candidates=("/opt/homebrew/bin/python3" "/usr/local/bin/python3" "$(command -v python3 || true)" "/Library/Frameworks/Python.framework/Versions/Current/bin/python3" "/usr/bin/python3")
fi
py=""
for candidate in "${candidates[@]}"; do
    if [[ -n "$candidate" ]] && "$candidate" -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        py="$("$candidate" -I -B -c 'import sys; print(sys.executable)')"
        break
    fi
done
if [[ -z "$py" ]]; then
    echo '需要 Python 3.11 或更高版本。可设置 PYTHON_BIN 指向解释器。' >&2
    exit 1
fi
cd "$repo"
if [[ -e "$bundle" || -L "$bundle" ]]; then
    id="$(/usr/bin/plutil -extract CFBundleIdentifier raw "$dir/Info.plist" 2>/dev/null || true)"
    if [[ -L "$bundle" || "$id" != "io.github.obsidianlocalqa.desktop" ]]; then
        echo '目标位置已有其它应用，请改用空的输出目录。' >&2
        exit 1
    fi
fi
mkdir -p "$dir/MacOS" "$dir/Resources/src" "$cache"
# Only these runtime modules belong in the bundle. Do not copy a vault, model,
# tests, Python caches or the build environment into Resources.
for module in bridge.py vault.py inference.py reading.py; do
    /usr/bin/install -m 644 "src/$module" "$dir/Resources/src/$module"
done
"$py" -I -B - "$dir/Resources/runtime.json" <<'PYCONFIG'
import json
import os
from pathlib import Path
import sys

config = {k: os.environ[k] for k in ("NOTES_MODEL", "NOTES_EXCLUDE", "NOTES_OLLAMA") if os.environ.get(k)}
if "NOTES_OLLAMA" in config and not os.path.isabs(config["NOTES_OLLAMA"]):
    sys.exit("NOTES_OLLAMA 应为绝对路径。")
# NOTES_VAULT is intentionally runtime-only. The user's selection stays on their Mac.
config["PYTHON_BIN"] = sys.executable
Path(sys.argv[1]).write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
PYCONFIG
cat > "$dir/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>io.github.obsidianlocalqa.desktop</string>
  <key>CFBundleDevelopmentRegion</key><string>zh_CN</string>
  <key>CFBundleLocalizations</key><array><string>zh_CN</string></array>
  <key>CFBundleExecutable</key><string>NotesDesk</string>
  <key>CFBundleIconFile</key><string>Notebook.icns</string>
  <key>CFBundleName</key><string>笔记问答</string>
  <key>CFBundleDisplayName</key><string>笔记问答</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>2</string>
  <key>CFBundleShortVersionString</key><string>1.1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST
/usr/bin/plutil -lint "$dir/Info.plist"
# Rasterize the drawn book mark at every macOS icon size without running a GUI.
if [[ ! -s "$dir/Resources/Notebook.icns" ]]; then
    ICONFILE="$dir/Resources/Notebook.icns" /usr/bin/swift -module-cache-path "$cache" - <<'SWIFT'
import Foundation
import CoreGraphics
import ImageIO
let icon = URL(fileURLWithPath: ProcessInfo.processInfo.environment["ICONFILE"]!)
let types = [16: ["icp4", "ic11"], 32: ["icp5", "ic12"], 128: ["ic07","ic13"], 256: ["ic08","ic14"], 512: ["ic09","ic10"]]
func part(_ type: String, _ bytes: Data) -> Data {
    var n = UInt32(8 + bytes.count).bigEndian
    return Data(type.utf8) + withUnsafeBytes(of: &n) { Data($0) } + bytes
}
var pieces = Data()
for n in [16, 32, 128, 256, 512] {
    for multiple in [1, 2] {
        let px = n * multiple
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        let context = CGContext(data: nil, width: px, height: px, bitsPerComponent: 8, bytesPerRow: 0, space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.scaleBy(x: CGFloat(px) / 1024, y: CGFloat(px) / 1024)
        let box = CGPath(roundedRect: CGRect(x: 100,y: 100,width: 824,height: 824), cornerWidth: 185,cornerHeight: 185, transform: nil)
        context.saveGState()
        context.setShadow(offset: CGSize(width: 0, height: -11), blur: 25, color: CGColor(gray: 0, alpha: 0.20))
        context.setFillColor(CGColor(gray: 0.2, alpha: 1))
        context.addPath(box)
        context.fillPath()
        context.restoreGState()
        context.addPath(box)
        context.clip()
        let g = CGGradient(colorsSpace: space, colors: [CGColor(red: 0.12,green: 0.65,blue: 0.57,alpha: 1), CGColor(red: 0,green: 0.25,blue: 0.29,alpha: 1)] as CFArray, locations: [0,1])!
        context.drawLinearGradient(g,start: CGPoint(x: 130,y: 916),end: CGPoint(x: 723,y: 105),options: [.drawsBeforeStartLocation,.drawsAfterEndLocation])
        for side in [false, true] {
            context.saveGState()
            if side { context.translateBy(x:1024,y:0); context.scaleBy(x:-1,y:1) }
            context.move(to:CGPoint(x:230,y:675))
            context.addQuadCurve(to:CGPoint(x:491,y:614),control:CGPoint(x:376,y:694))
            context.addLine(to:CGPoint(x:491,y:276))
            context.addQuadCurve(to:CGPoint(x:230,y:337),control:CGPoint(x:380,y:356))
            context.closePath()
            context.setFillColor(CGColor(gray:1,alpha:side ? 1 : 0.88))
            context.fillPath()
            context.restoreGState()
        }
        context.setFillColor(CGColor(red: 1, green: 0.76, blue: 0.30, alpha: 1))
        context.move(to:CGPoint(x:614,y:723))
        context.addLine(to:CGPoint(x:703,y:723))
        context.addLine(to:CGPoint(x:703,y:485))
        context.addLine(to:CGPoint(x:659,y:521))
        context.addLine(to:CGPoint(x:614,y:485))
        context.closePath()
        context.fillPath()
        let blob = NSMutableData()
        let writer = CGImageDestinationCreateWithData(blob as CFMutableData, "public.png" as CFString, 1, nil)!
        CGImageDestinationAddImage(writer, context.makeImage()!, nil)
        precondition(CGImageDestinationFinalize(writer))
        pieces.append(part(types[n]![multiple-1], blob as Data))
    }
}
try part("icns", pieces).write(to: icon, options: .atomic)
SWIFT
fi
/usr/bin/swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx14.0" -module-cache-path "$cache" -O app/Window.swift -o "$dir/MacOS/NotesDesk"
/usr/bin/codesign --force --sign - --timestamp=none "$bundle"
"$dir/MacOS/NotesDesk" --self-test
printf '%s\n' "$bundle"
