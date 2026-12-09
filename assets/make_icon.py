#!/usr/bin/env python3
"""Create app icons for Windows (.ico) and macOS (.icns)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
PNG = ROOT / "icon.png"
ICO = ROOT / "icon.ico"


def draw_icon(size: int = 256) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = size * 0.06
    draw.rounded_rectangle(
        (margin, margin, size - margin, size - margin),
        radius=size * 0.22,
        fill=(37, 99, 235, 255),
    )
    try:
        font = ImageFont.truetype("Arial Bold.ttf", int(size * 0.42))
    except OSError:
        try:
            font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", int(size * 0.42))
        except OSError:
            font = ImageFont.load_default()
    text = "@"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((size - tw) / 2, (size - th) / 2 - size * 0.04), text, fill="white", font=font)
    return image


def write_icns(png_path: Path) -> None:
    if sys.platform != "darwin":
        return
    iconset = ROOT / "icon.iconset"
    iconset.mkdir(exist_ok=True)
    sizes = {
        16: "icon_16x16.png",
        32: "icon_16x16@2x.png",
        32: "icon_32x32.png",
        64: "icon_32x32@2x.png",
        128: "icon_128x128.png",
        256: "icon_128x128@2x.png",
        256: "icon_256x256.png",
        512: "icon_256x256@2x.png",
        512: "icon_512x512.png",
        1024: "icon_512x512@2x.png",
    }
    # dict literal overwrites duplicate keys; write each filename explicitly instead
    mapping = [
        (16, "icon_16x16.png"),
        (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"),
        (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"),
        (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"),
        (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"),
        (1024, "icon_512x512@2x.png"),
    ]
    source = Image.open(png_path).convert("RGBA")
    for edge, name in mapping:
        source.resize((edge, edge), Image.Resampling.LANCZOS).save(iconset / name)
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(ROOT / "icon.icns")], check=False)


def main() -> None:
    image = draw_icon(1024)
    image.save(PNG)
    image.save(
        ICO,
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    write_icns(PNG)
    print(f"Wrote {PNG} and {ICO}")


if __name__ == "__main__":
    main()
