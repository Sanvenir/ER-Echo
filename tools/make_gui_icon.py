#!/usr/bin/env python3
"""Draw the original Echo crest for the executable, window and system tray."""

from __future__ import annotations

import pathlib

from PIL import Image, ImageDraw

OUT = pathlib.Path(__file__).resolve().parent / "setup_art" / "echo.ico"
SIZE = 256
SIZES = [(size, size) for size in (16, 20, 24, 32, 40, 48, 64, 128, 256)]


def draw(size: int) -> Image.Image:
    tile = Image.new("RGBA", (SIZE * 3, SIZE * 3))
    draw = ImageDraw.Draw(tile)

    def scaled(points):
        return [(x * 3, y * 3) for x, y in points]

    def shape(points, color):
        draw.polygon(scaled(points), fill=color)

    def stroke(points, color, width):
        draw.line(scaled(points), fill=color, width=width * 3, joint="curve")

    shape(((48, 10), (207, 10), (246, 49), (246, 206), (207, 245), (48, 245), (9, 206), (9, 49)),
          "#ae905b")
    shape(((52, 20), (203, 20), (236, 53), (236, 202), (203, 235), (52, 235), (19, 202), (19, 53)),
          "#20211b")
    shape(((57, 30), (198, 30), (226, 58), (226, 197), (198, 225), (57, 225), (29, 197), (29, 58)),
          "#29261b")
    shape(((128, 38), (177, 107), (128, 168), (79, 107)), "#efd39a")
    shape(((128, 62), (157, 107), (128, 145), (99, 107)), "#3d3423")
    shape(((128, 82), (143, 107), (128, 132), (113, 107)), "#b69861")
    stroke(((57, 116), (128, 185), (199, 116)), "#c6a66c", 12)
    stroke(((77, 167), (128, 216), (179, 167)), "#987a50", 11)
    return tile.resize((size, size), Image.Resampling.LANCZOS)


def tray_size() -> Image.Image:
    image = Image.new("RGBA", (16, 16))
    draw = ImageDraw.Draw(image)
    draw.polygon(((3, 0), (12, 0), (15, 3), (15, 12), (12, 15), (3, 15), (0, 12), (0, 3)),
                 fill="#29261b", outline="#aa8e59")
    draw.line(((7, 2), (11, 6), (7, 10), (3, 6), (7, 2)), fill="#f6dea5")
    draw.point((7, 6), fill="#d5b97e")
    draw.line(((3, 9), (7, 13), (11, 9)), fill="#d5b97e")
    return image


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    base = draw(SIZE)
    base.save(OUT, sizes=SIZES, append_images=[tray_size()])
    print(f"[ok] {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
