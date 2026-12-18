"""Which files may be uploaded, and whether a file's bytes match the type it claims (Step 1.2).

[Recommended] allowlist (ADR-0019): the document types BS §6.3 lists arrive as PDFs, scans or
photos, and spreadsheets/CSV exports. Anything else is refused before an upload link is issued.
The declared type is checked again against the file's first bytes after upload ("sniffing"), so a
renamed executable or an HTML page cannot be stored as a PDF.

Pure functions only: no I/O, so every rule is unit-tested.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

# How many leading bytes the sniffers need (PDF allows its header anywhere in the first 1 KiB).
HEAD_BYTES = 8192


@dataclass(frozen=True, slots=True)
class FileType:
    content_type: str
    extensions: tuple[str, ...]
    label: str


ALLOWED: dict[str, FileType] = {
    t.content_type: t
    for t in (
        FileType("application/pdf", (".pdf",), "PDF"),
        FileType("image/png", (".png",), "PNG image"),
        FileType("image/jpeg", (".jpg", ".jpeg"), "JPEG image"),
        FileType("image/tiff", (".tif", ".tiff"), "TIFF image"),
        FileType("text/csv", (".csv",), "CSV"),
        FileType(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            (".xlsx",),
            "Excel workbook",
        ),
    )
}

MAX_NAME_LENGTH = 200


class FileNameError(ValueError):
    """The file name cannot be stored (empty, too long, or wrong extension)."""


def clean_file_name(raw: str) -> str:
    """The name to store and show: last path segment, no control characters, trimmed.

    Browsers send only a base name, but a crafted request may not; path separators of either OS are
    stripped so a name can never point outside the document's own key.
    """
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = unicodedata.normalize("NFC", name).strip().strip(".")
    if not name:
        raise FileNameError("The file has no usable name.")
    if len(name) > MAX_NAME_LENGTH:
        raise FileNameError(f"The file name is longer than {MAX_NAME_LENGTH} characters.")
    return name


def check_extension(name: str, content_type: str) -> None:
    """The extension must be one the declared type uses (case-insensitive)."""
    ftype = ALLOWED.get(content_type)
    if ftype is None:
        raise FileNameError("This file type is not accepted.")
    if not name.lower().endswith(ftype.extensions):
        raise FileNameError(f"A {ftype.label} file must end in {' or '.join(ftype.extensions)}.")


def _is_text(head: bytes) -> bool:
    if not head or b"\x00" in head:
        return False
    # A multi-byte UTF-8 character may be cut at the end of the sample; ignore the last 3 bytes.
    sample = head if len(head) < HEAD_BYTES else head[:-3]
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        try:
            sample.decode("cp1252")  # spreadsheet exports from Windows
        except UnicodeDecodeError:
            return False
    lowered = sample[:512].lstrip().lower()
    # An HTML or SVG document is not a CSV, whatever its name says.
    return not lowered.startswith((b"<!doctype", b"<html", b"<svg", b"<?xml", b"<script"))


def content_matches(content_type: str, head: bytes) -> bool:
    """True when the file's first bytes are what `content_type` promises."""
    if content_type == "application/pdf":
        return b"%PDF-" in head[:1024]
    if content_type == "image/png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/jpeg":
        return head.startswith(b"\xff\xd8\xff")
    if content_type == "image/tiff":
        return head.startswith((b"II*\x00", b"MM\x00*"))
    if content_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        return head.startswith(b"PK\x03\x04")
    if content_type == "text/csv":
        return _is_text(head)
    return False
