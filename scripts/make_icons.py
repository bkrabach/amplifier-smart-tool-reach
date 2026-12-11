"""Draw the extension's icons: the project's mark, the R of its site in a rounded square.

Run from the repository root: ``uv run python scripts/make_icons.py``. The PNG files it writes are
committed; run it again only when the mark changes. It draws eight times larger and scales down.
"""

from pathlib import Path

from PIL import Image, ImageDraw

SQUARE, STROKE = "#213e36", "#f4f2ea"
# The site's path, M18 46V18h13c15 0 15 18 0 18H18m14 0 13 10, in a 64-unit box.
STEM = [(18, 46), (18, 18), (31, 18)]
BOWL = ((31, 18), (46, 18), (46, 36), (31, 36))
LEG = [(32, 36), (45, 46)]


def bowl(steps=48):
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = BOWL
    for step in range(steps + 1):
        t = step / steps
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t**2, t**3
        yield (a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3)


def mark(size):
    scale = 8 * size / 64
    image = Image.new("RGBA", (8 * size, 8 * size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, 8 * size - 1, 8 * size - 1], radius=16 * scale, fill=SQUARE)
    width = 6 * scale
    for points in ([*STEM, *list(bowl())[1:], (18, 36)], LEG):
        scaled = [(x * scale, y * scale) for x, y in points]
        draw.line(scaled, fill=STROKE, width=round(width), joint="curve")
        for x, y in scaled[1:-1]:  # round the corners between the straight parts
            draw.ellipse([x - width / 2, y - width / 2, x + width / 2, y + width / 2], fill=STROKE)
    # Scaled with the colours weighted by their opacity, so the cut corners leave no dark fringe.
    return image.convert("RGBa").resize((size, size), Image.LANCZOS).convert("RGBA")


def main():
    folder = Path(__file__).resolve().parent.parent / "common/amplifier_reach/extension"
    for size in (16, 32, 48, 128):
        mark(size).save(folder / f"icon-{size}.png", optimize=True)


if __name__ == "__main__":
    main()
