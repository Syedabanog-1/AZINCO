"""Turn a stored file into page images for OCR. Files come from clients: every limit is hard.

PDF pages are rendered with PDFium; images are re-encoded with Pillow. Nothing embedded in a file
(scripts, forms, attachments, links) is run or followed.
"""

from __future__ import annotations

import io
import warnings

import pypdfium2 as pdfium
from PIL import Image, ImageOps, ImageSequence

MAX_PAGES = 50  # [Recommended] longer files go to a person
MAX_PIXELS = 40_000_000  # per page
RENDER_DPI = 200
MIN_WIDTH = 50


class UnreadableFileError(RuntimeError):
    """The file cannot be turned into pages; a person has to look at it."""


def to_pages(content_type: str, data: bytes) -> tuple[bytes, ...]:
    if content_type == "application/pdf":
        return _pdf(data)
    if content_type in ("image/png", "image/jpeg", "image/tiff"):
        return _image(data)
    raise UnreadableFileError(f"no page reader for {content_type}")


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.convert("RGB").save(out, format="PNG")
    return out.getvalue()


def _pdf(data: bytes) -> tuple[bytes, ...]:
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:  # damaged, or needs a password
        raise UnreadableFileError("the PDF cannot be opened") from exc
    try:
        count = len(document)
        if not 1 <= count <= MAX_PAGES:
            raise UnreadableFileError(f"the PDF has {count} pages (limit {MAX_PAGES})")
        pages: list[bytes] = []
        for index in range(count):
            page = document[index]
            try:
                width, height = page.get_size()
                scale = RENDER_DPI / 72
                if width * height * scale * scale > MAX_PIXELS:
                    raise UnreadableFileError("a PDF page is too large")
                pages.append(_png(page.render(scale=scale).to_pil()))
            finally:
                page.close()
        return tuple(pages)
    except pdfium.PdfiumError as exc:
        raise UnreadableFileError("a PDF page cannot be rendered") from exc
    finally:
        document.close()


def _image(data: bytes) -> tuple[bytes, ...]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "TIFF")) as image:
                frames = getattr(image, "n_frames", 1)
                if frames > MAX_PAGES:
                    raise UnreadableFileError(f"the file has {frames} pages (limit {MAX_PAGES})")
                pages: list[bytes] = []
                for frame in ImageSequence.Iterator(image):
                    if frame.width * frame.height > MAX_PIXELS or frame.width < MIN_WIDTH:
                        raise UnreadableFileError("the image size is outside the limits")
                    pages.append(_png(ImageOps.exif_transpose(frame)))
                return tuple(pages)
    except UnreadableFileError:
        raise
    except (OSError, ValueError, SyntaxError, Warning, Image.DecompressionBombError) as exc:
        raise UnreadableFileError("the image cannot be read") from exc
