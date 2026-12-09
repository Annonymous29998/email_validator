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


def draw_splash(width: int = 640, height: int = 360) -> Image.Image:
    image = Image.new("RGBA", (width, height), (11, 18, 32, 255))
    draw = ImageDraw.Draw(image)
    icon = draw_icon(96)
    image.alpha_composite(icon, ((width - 96) // 2, 88))
    try:
        title_font = ImageFont.truetype("Arial Bold.ttf", 28)
        sub_font = ImageFont.truetype("Arial.ttf", 16)
    except OSError:
        try:
            title_font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 28)
            sub_font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 16)
        except OSError:
            title_font = ImageFont.load_default()
            sub_font = title_font
    title = "Email Validator"
    sub = "Starting…"
    tb = draw.textbbox((0, 0), title, font=title_font)
    sb = draw.textbbox((0, 0), sub, font=sub_font)
    draw.text(((width - (tb[2] - tb[0])) / 2, 210), title, fill=(232, 238, 252, 255), font=title_font)
    draw.text(((width - (sb[2] - sb[0])) / 2, 250), sub, fill=(147, 164, 195, 255), font=sub_font)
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
    splash = ROOT / "splash.png"
    draw_splash().save(splash)
    write_icns(PNG)
    print(f"Wrote {PNG}, {ICO}, and {splash}")


if __name__ == "__main__":
    main()
