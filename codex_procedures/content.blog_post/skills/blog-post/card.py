#!/usr/bin/env python3
"""Render the LinkedIn image for a post: 1080 x 1350, the client's logo at the top, one picture
in the middle and the headline at the bottom, with its highlight in the accent colour.

    python3 card.py --spec /home/tin-work/scratch/card.json

The spec is JSON. The colours, font and logo come from the "Social image" section of blog.md:

    {
      "headline": "LinkedIn secretly scores your knowledge of 100+ topics, even if you never post",
      "highlight": "100+ topics",
      "art": "public/blog/credibility-scores/header.svg",
      "art_recolor": true,
      "rows": [],
      "background": "#F7F5EF", "text": "#26231C", "muted": "#5F594C", "accent": "#F64800",
      "font": "public/fonts/Inter-Variable.woff2",
      "logo": "public/logo.svg", "logo_recolor": true,
      "out": "/home/tin-work/scratch/screenshots/linkedin-card.png"
    }

The middle holds either `art` or `rows`. `art` is an image file: the post's header, or a
screenshot of its header object. With `art_recolor` it is drawn as a one-colour shape in the
text colour, for a one-colour header. `rows` is a short table of the finding instead, at most
five: [{"label": "Google Tag", "value": "no California", "hot": true}]; a hot row is set in the
accent colour. Paths are relative to the current directory (the website repository) or
absolute. `font` is optional; without it the card uses a plain system sans. The highlight must
be part of the headline; "" sets none.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import subprocess
import sys
from pathlib import Path

WIDTH, HEIGHT = 1080, 1350
SCRATCH = Path("/home/tin-work/scratch")
PLAYWRIGHT = "/opt/tin-lite/diagram/node_modules/playwright/index.mjs"
BROWSERS = "/opt/tin-lite/diagram/browsers"
TYPES = {".svg": "image/svg+xml", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf"}


def data_url(path: str) -> str:
    file = Path(path)
    kind = TYPES.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0] or "image/png"
    return f"data:{kind};base64,{base64.b64encode(file.read_bytes()).decode()}"


def picture(path: str | None, recolor: bool, colour: str, css_class: str) -> str:
    if not path:
        return ""
    url = data_url(path)
    if recolor:
        mask = f"url('{url}') left center / contain no-repeat"
        style = f"background:{colour};-webkit-mask:{mask};mask:{mask}"
        return f'<div class="{css_class}" style="{style}"></div>'
    return f'<img class="{css_class}" src="{url}" alt="">'


def headline_html(headline: str, highlight: str) -> str:
    if highlight and highlight in headline:
        before, _, after = headline.partition(highlight)
        return f"{html.escape(before)}<em>{html.escape(highlight)}</em>{html.escape(after)}"
    return html.escape(headline)


def rows_html(rows: list) -> str:
    cells = []
    for row in rows[:5]:
        hot = " hot" if row.get("hot") else ""
        cells.append(
            f'<div class="row{hot}"><span>{html.escape(str(row.get("label", "")))}</span>'
            f"<b>{html.escape(str(row.get('value', '')))}</b></div>"
        )
    return f'<div class="rows">{"".join(cells)}</div>'


def page(spec: dict) -> str:
    font = spec.get("font")
    face = f"@font-face{{font-family:Card;src:url('{data_url(font)}')}}" if font else ""
    text, accent = spec["text"], spec["accent"]
    muted = spec.get("muted") or text
    if spec.get("rows"):
        middle = rows_html(spec["rows"])
    else:
        middle = picture(spec.get("art"), bool(spec.get("art_recolor")), text, "art")
    logo = picture(spec.get("logo"), bool(spec.get("logo_recolor")), text, "logo")
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
{face}
*{{margin:0;box-sizing:border-box}}
body{{width:{WIDTH}px;height:{HEIGHT}px;background:{spec["background"]};color:{text};
  font-family:Card,Inter,"Helvetica Neue",Arial,sans-serif;display:flex;flex-direction:column;
  padding:88px;-webkit-font-smoothing:antialiased}}
.logo{{height:48px;width:200px;flex-shrink:0;object-fit:contain;object-position:left center}}
.middle{{flex:1;min-height:0;display:flex;align-items:center;padding:64px 0}}
.art{{width:100%;height:100%;max-height:560px;object-fit:contain}}
.rows{{width:100%;border-top:2px solid {text}}}
.row{{display:flex;justify-content:space-between;align-items:baseline;gap:32px;padding:30px 0;
  border-bottom:1px solid color-mix(in srgb,{text} 14%,transparent)}}
.row span{{font-size:44px;letter-spacing:-0.03em}}
.row b{{font-weight:400;font-size:34px;color:{muted};text-align:right}}
.row.hot b{{color:{accent};font-weight:600}}
h1{{font-weight:400;font-size:96px;line-height:1.083;letter-spacing:-0.035em;flex-shrink:0;
  max-height:640px;overflow:hidden}}
h1 em{{font-style:normal;color:{accent}}}
</style></head><body>
{logo}
<div class="middle">{middle}</div>
<h1 id="h">{headline_html(str(spec["headline"]), str(spec.get("highlight") or ""))}</h1>
<script>
const h=document.getElementById("h");let size=96;
while(h.scrollHeight>h.clientHeight+1&&size>56){{size-=4;h.style.fontSize=size+"px";}}
</script></body></html>"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    spec = json.loads(Path(parser.parse_args().spec).read_text())
    missing = [f for f in ("headline", "background", "text", "accent") if not spec.get(f)]
    if missing:
        print(f"card.json needs {', '.join(missing)}", file=sys.stderr)
        return 2
    out = Path(spec.get("out") or SCRATCH / "screenshots" / "linkedin-card.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    card = SCRATCH / "card.html"
    card.write_text(page(spec))
    script = SCRATCH / "card-render.mjs"
    script.write_text(
        f"""process.env.PLAYWRIGHT_BROWSERS_PATH = {json.dumps(BROWSERS)};
const {{ chromium }} = await import({json.dumps(PLAYWRIGHT)});
const browser = await chromium.launch({{ headless: true }});
const page = await browser.newPage({{ viewport: {{ width: {WIDTH}, height: {HEIGHT} }} }});
await page.goto({json.dumps(card.as_uri())}, {{ waitUntil: "load" }});
await page.evaluate(() => document.fonts.ready);
await page.screenshot({{ path: {json.dumps(str(out))} }});
await browser.close();
"""
    )
    subprocess.run(["node", str(script)], check=True)  # noqa: S603, S607 — the sandbox's own node
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
