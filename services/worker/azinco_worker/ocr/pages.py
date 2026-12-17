"""Pre-rendered golden-set pages, checked by hash (ADR-0010).

Urdu pages need complex text shaping (Pillow + libraqm + FriBiDi), which Pillow's Windows wheels
do not have. So the pages are rendered once where shaping works, saved with a manifest of SHA-256
hashes, and every machine reads those exact bytes. A page that is missing, changed or rendered by
another renderer version stops the trial - it is never re-drawn silently.

    python -m azinco_worker.ocr render goldens/sets/invoices-synthetic-ur/v1 \\
        goldens/pages/invoices-synthetic-ur-v1 --all
    python -m azinco_worker.ocr trial goldens/sets/invoices-synthetic-ur/v1 \\
        --pages goldens/pages/invoices-synthetic-ur-v1 --engine paddleocr --out r.json
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from azinco_worker.goldens.core import GoldenSet
from azinco_worker.goldens.model import Item
from azinco_worker.ocr.engines import OcrError
from azinco_worker.ocr.render import render_item

MANIFEST = "pages.json"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_pages(golden: GoldenSet, out_dir: Path, render_version: str) -> int:
    """Render every item to `<item_id>.png` and write the hash manifest."""
    out_dir.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for item in golden.items:
        data = render_item(item)
        (out_dir / f"{item.item_id}.png").write_bytes(data)
        hashes[item.item_id] = _sha256(data)
    manifest = {
        "set_id": golden.manifest.set_id,
        "set_version": golden.manifest.version,
        "items_sha256": golden.manifest.items_sha256,
        "render_version": render_version,
        "pages": hashes,
    }
    (out_dir / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", "utf-8")
    return len(hashes)


class PageStore:
    """Reads pre-rendered pages after checking they belong to this set and renderer version."""

    def __init__(self, pages_dir: Path, golden: GoldenSet, render_version: str):
        path = pages_dir / MANIFEST
        if not path.is_file():
            raise OcrError(f"no {MANIFEST} in {pages_dir}")
        manifest = json.loads(path.read_text("utf-8"))
        expected = {
            "set_id": golden.manifest.set_id,
            "set_version": golden.manifest.version,
            "items_sha256": golden.manifest.items_sha256,
            "render_version": render_version,
        }
        for key, value in expected.items():
            if manifest.get(key) != value:
                raise OcrError(
                    f"pages do not match: {key} is {manifest.get(key)!r}, need {value!r}"
                )
        self._dir = pages_dir
        self._hashes: dict[str, str] = manifest["pages"]

    def page(self, item: Item) -> bytes:
        want = self._hashes.get(item.item_id)
        if want is None:
            raise OcrError(f"no page for {item.item_id}")
        data = (self._dir / f"{item.item_id}.png").read_bytes()
        if _sha256(data) != want:
            raise OcrError(f"page {item.item_id} has changed (hash mismatch)")
        return data
