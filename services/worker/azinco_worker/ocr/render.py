"""[MOCK] Render synthetic golden-set documents as page images for the OCR trial (DEC-09).

Deterministic: the same item always produces the same image bytes (seeded by the item id), so
trial reports are reproducible. `clean` and `adversarial` items render as a clean scan; `noisy`
items add a slight skew, blur, speckle noise and JPEG compression, like a phone photo or fax.
Only synthetic documents may be rendered here - never client data.
"""

from __future__ import annotations

import hashlib
import io
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from azinco_worker.goldens.model import Difficulty, Item

PAGE_W, PAGE_H = 1240, 1754  # A4 at 150 dpi
MARGIN = 90
FONT_PX = 26
LINE_GAP = 14


def _seed(item_id: str) -> int:
    return int.from_bytes(hashlib.sha256(item_id.encode("utf-8")).digest()[:8], "big")


def render_text(text: str, *, seed: int, noisy: bool) -> bytes:
    """Draw `text` on a white A4 page; return PNG bytes."""
    font = ImageFont.load_default(size=FONT_PX)
    page = Image.new("L", (PAGE_W, PAGE_H), color=255)
    draw = ImageDraw.Draw(page)
    y = MARGIN
    for line in text.splitlines():
        if y > PAGE_H - MARGIN:
            break
        draw.text((MARGIN, y), line, fill=0, font=font)
        y += FONT_PX + LINE_GAP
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
        item.document, seed=_seed(item.item_id), noisy=item.difficulty is Difficulty.NOISY
    )
