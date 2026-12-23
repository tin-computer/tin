"""The image in "AI answers measured" (main_channel_ai): how often AI answers mention the
client and how often they recommend it, a tile each, side by side.

Each tile shows its title, the latest percent and a bar per measurement, with the percent above
the bar and the date below it. The latest bar is green. Both tiles share one scale, so a bar in
one can be read against a bar in the other. Colors, fonts and tile size are the weekly update's
(weekly_update_chart).
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date

from PIL import Image, ImageDraw

from tin_lite.weekly_update_chart import (
    HEIGHT,
    INK,
    MOSS,
    MUTED,
    PAD,
    PAPER,
    RULE,
    SAND,
    TILE,
    _font,
    _s,
)

# The most bars whose date still fits under each one.
MOST = 6
GAP = 10
# A bar is never wider than this, so one measurement doesn't fill the tile.
WIDEST = 78
TOP, BASE = 206, HEIGHT - PAD - 28


@dataclass(frozen=True)
class Measured:
    """One measurement: its date and the two shares, in whole percent."""

    day: date
    mentioned: int
    recommended: int


def day_label(day: date) -> str:
    return f"{day:%b} {day.day}"


def _tile(
    draw: ImageDraw.ImageDraw, title: str, bars: list[tuple[str, int]], left: int, peak: int
) -> None:
    x0, x1 = left + PAD, left + TILE - PAD
    draw.text((_s(x0), _s(PAD)), title, font=_font("sans-regular", 22), fill=MUTED)
    draw.text((_s(x0), _s(PAD + 34)), f"{bars[-1][1]}%", font=_font("mono-bold", 60), fill=INK)
    small = _font("mono-regular", 17)
    width = min((x1 - x0 - GAP * (MOST - 1)) / MOST, WIDEST)
    for index, (label, percent) in enumerate(bars):
        bx = x0 + index * (width + GAP)
        middle, latest = _s(bx + width / 2), index == len(bars) - 1
        height = max((BASE - TOP) * percent / peak, 2 if percent else 0)
        if height:
            draw.rectangle(
                (_s(bx), _s(BASE - height), _s(bx + width), _s(BASE)),
                fill=MOSS if latest else SAND,
            )
        color = INK if latest else MUTED
        draw.text(
            (middle, _s(BASE - height - 7)), f"{percent}%", font=small, fill=color, anchor="ms"
        )
        draw.text((middle, _s(BASE + 24)), label, font=small, fill=color, anchor="ms")
    draw.line((_s(x0), _s(BASE), _s(x1), _s(BASE)), fill=RULE, width=_s(1.5))


def render(measured: list[Measured]) -> bytes:
    """The chart as PNG bytes, from the measurements oldest first. Only the last MOST show."""

    if not measured:
        raise ValueError("the chart needs a measurement")
    shown = measured[-MOST:]
    peak = max(max(m.mentioned, m.recommended) for m in shown) or 1
    image = Image.new("RGB", (_s(TILE * 2), _s(HEIGHT)), PAPER)
    draw = ImageDraw.Draw(image)
    labels = [day_label(m.day) for m in shown]
    _tile(draw, "Mentioned", list(zip(labels, [m.mentioned for m in shown], strict=True)), 0, peak)
    _tile(
        draw,
        "Recommended",
        list(zip(labels, [m.recommended for m in shown], strict=True)),
        TILE,
        peak,
    )
    draw.line((_s(TILE), _s(PAD), _s(TILE), _s(HEIGHT - PAD)), fill=RULE, width=_s(1))
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()
