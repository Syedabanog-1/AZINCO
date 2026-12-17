"""[MOCK] Render synthetic golden-set documents as page images for the OCR trial (DEC-09).

Deterministic: the same item always produces the same image bytes (seeded by the item id), so
trial reports are reproducible. `clean` and `adversarial` items render as a clean scan; `noisy`
items add a slight skew, blur, speckle noise and JPEG compression, like a phone photo or fax.

Urdu items (`render_style` "naskh" or "nastaliq") are shaped with HarfBuzz (Pillow + libraqm);
lines that start with Urdu text are right-aligned and laid out right-to-left. Without libraqm
Urdu would be drawn as unjoined letters in the wrong order, so rendering stops instead (Pillow's
Windows wheels need FriBiDi for that; use the committed pages, `pages.py`). Fonts are the
OFL-licensed Noto fonts in `goldens/fonts` (or `AZINCO_FONTS_DIR`).
Only synthetic documents may be rendered here - never client data.
"""

from __future__ import annotations

import hashlib
import io
import os
import random
import re
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

from azinco_worker.goldens.model import Difficulty, Item

PAGE_W, PAGE_H = 1240, 1754  # A4 at 150 dpi
MARGIN = 90
FONT_PX = 26
LINE_GAP = 14
_URDU_FONT = {
    "naskh": ("NotoNaskhArabic.ttf", 30, 2.0),
    "nastaliq": ("NotoNastaliqUrdu.ttf", 30, 2.4),
}
_RTL_START = re.compile(r"^\s*[\u0600-\u06ff]")

Font = ImageFont.FreeTypeFont | ImageFont.ImageFont


class RenderError(RuntimeError):
    pass


def fonts_dir() -> Path:
    env = os.environ.get("AZINCO_FONTS_DIR")
    if env:
        return Path(env)
    for parent in Path(__file__).resolve().parents:  # repo checkout or /app in the test image
        candidate = parent / "goldens" / "fonts"
        if candidate.is_dir():
            return candidate
    raise RenderError("goldens/fonts not found; set AZINCO_FONTS_DIR")


@cache
def _urdu_font(style: str) -> tuple[ImageFont.FreeTypeFont, int]:
    name, size, spacing = _URDU_FONT[style]
    path = fonts_dir() / name
    if not path.is_file():
        raise RenderError(f"missing font {path}")
    if not features.check_feature("raqm"):
        raise RenderError(
            "Urdu pages need Pillow with Raqm (FriBiDi), which this Python does not have; "
            "use the pre-rendered pages instead: trial --pages goldens/pages/<set>"
        )
    font = ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.RAQM)
    return font, int(size * spacing)


def _seed(item_id: str) -> int:
    return int.from_bytes(hashlib.sha256(item_id.encode("utf-8")).digest()[:8], "big")


def _draw_lines(draw: ImageDraw.ImageDraw, text: str, style: str | None) -> None:
    font: Font
    if style in _URDU_FONT:
        font, step = _urdu_font(style)
    else:
        font, step = ImageFont.load_default(size=FONT_PX), FONT_PX + LINE_GAP
    y = MARGIN
    for line in text.splitlines():
        if y > PAGE_H - MARGIN:
            break
        if style in _URDU_FONT and _RTL_START.match(line):
            width = draw.textlength(line, font=font, direction="rtl", language="ur")
            draw.text(
                (PAGE_W - MARGIN - width, y),
                line,
                fill=0,
                font=font,
                direction="rtl",
                language="ur",
            )
        else:
            draw.text((MARGIN, y), line, fill=0, font=font)
        y += step


def render_text(text: str, *, seed: int, noisy: bool, style: str | None = None) -> bytes:
    """Draw `text` on a white A4 page; return PNG bytes."""
    page = Image.new("L", (PAGE_W, PAGE_H), color=255)
    _draw_lines(ImageDraw.Draw(page), text, style)
    if noisy:
        rng = random.Random(seed)  # noqa: S311 - synthetic image noise, not security-sensitive
        page = page.rotate(rng.uniform(-1.5, 1.5), resample=Image.Resampling.BICUBIC, fillcolor=255)
        page = page.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.6, 1.1)))
        for _ in range(4000):  # speckle
            page.putpixel((rng.randrange(PAGE_W), rng.randrange(PAGE_H)), rng.choice((0, 90, 180)))
        jpeg = io.BytesIO()
        page.save(jpeg, format="JPEG", quality=rng.randint(35, 55))
        page = Image.open(io.BytesIO(jpeg.getvalue())).convert("L")
    out = io.BytesIO()
    page.save(out, format="PNG", optimize=False)
    return out.getvalue()


def render_item(item: Item) -> bytes:
    return render_text(
        item.document,
        seed=_seed(item.item_id),
        noisy=item.difficulty is Difficulty.NOISY,
        style=item.render_style,
    )
