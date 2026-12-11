"""The weekly update's image: two 13-week bar charts side by side (weekly_update.Panel).

Each panel shows its title, this week's number, the change against the earlier weeks' average
and thirteen bars, this week's in green. A week with no data is a gap, never a zero. Drawn with
Pillow in Tin's paper colors and the bundled Geist fonts (static/fonts, OFL), twice the size it
is shown at so it stays sharp on a retina screen.
"""

from __future__ import annotations

import io
from datetime import date, timedelta
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from tin_lite.weekly_update import Panel, number, short_day

FONTS = Path(__file__).resolve().parent / "static" / "fonts"
SCALE = 2
WIDTH, HEIGHT = 1200, 444
PAD = 44
PAPER = "#f7f5ef"
INK = "#26231c"
MUTED = "#6b6556"
RULE = "#d9d3c4"
SAND = "#d8ccb4"
MOSS = "#5d7a45"
DOWN = "#a1543f"


@cache
def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"geist-{name}.woff2"), size * SCALE)


def _s(value: float) -> int:
    return round(value * SCALE)


def _draw_panel(draw: ImageDraw.ImageDraw, panel: Panel, left: int, width: int, start: date):
    x0, x1 = left + PAD, left + width - PAD
    draw.text((_s(x0), _s(PAD)), panel.title, font=_font("sans-regular", 22), fill=MUTED)
    draw.text(
        (_s(x0), _s(PAD + 34)),
        number(panel.value),
        font=_font("mono-bold", 60),
        fill=INK,
    )
    line_color = (
        MOSS if panel.line.startswith("↑") else DOWN if panel.line.startswith("↓") else MUTED
    )
    draw.text((_s(x0), _s(PAD + 112)), panel.line, font=_font("mono-regular", 19), fill=line_color)

    top, base = 210, HEIGHT - PAD - 26
    known = [v for v in panel.bars if v is not None]
    peak = max(known) if known and max(known) > 0 else 1
    count = len(panel.bars)
    gap = 8
    bar = (x1 - x0 - gap * (count - 1)) / count
    for index, value in enumerate(panel.bars):
        if value is None:
            continue
        height = max((base - top) * value / peak, 2 if value > 0 else 0)
        bx = x0 + index * (bar + gap)
        if height:
            draw.rectangle(
                (_s(bx), _s(base - height), _s(bx + bar), _s(base)),
                fill=MOSS if index == count - 1 else SAND,
            )
    draw.line((_s(x0), _s(base), _s(x1), _s(base)), fill=RULE, width=_s(1.5))
    small = _font("mono-regular", 14)
    first = start - timedelta(days=7 * (count - 1))
    draw.text((_s(x0), _s(base + 8)), short_day(first), font=small, fill=MUTED)
    label = short_day(start)
    draw.text(
        (_s(x1) - draw.textlength(label, font=small), _s(base + 8)), label, font=small, fill=MUTED
    )


def render(panels: list[Panel], start: date) -> bytes:
    """The chart as PNG bytes: one panel per entry (one or two), `start` this week's Monday."""
    if not 1 <= len(panels) <= 2:
        raise ValueError("the chart holds one or two panels")
    image = Image.new("RGB", (_s(WIDTH), _s(HEIGHT)), PAPER)
    draw = ImageDraw.Draw(image)
    width = WIDTH // len(panels)
    for index, panel in enumerate(panels):
        _draw_panel(draw, panel, index * width, width, start)
        if index:
            x = index * width
            draw.line((_s(x), _s(PAD), _s(x), _s(HEIGHT - PAD)), fill=RULE, width=_s(1))
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()
