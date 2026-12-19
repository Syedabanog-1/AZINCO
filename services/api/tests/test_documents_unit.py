"""Unit tests for upload rules and the clamd client (no database, no storage, no real ClamAV)."""

from __future__ import annotations

import hashlib
import socket
import struct
import threading
from collections.abc import Iterator

import pytest
from hypothesis import given
from hypothesis import strategies as st

from azinco_api.documents.filetypes import (
    ALLOWED,
    FileNameError,
    check_extension,
    clean_file_name,
    content_matches,
)
from azinco_api.documents.scanner import ClamdScanner, ScannerUnavailableError, parse_reply
from azinco_api.documents.storage import content_disposition, document_key, incoming_key

PDF = b"%PDF-1.7\n%synthetic\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
XLSX = b"PK\x03\x04" + b"\x00" * 16


# ---------------------------------------------------------------------------- file names
@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("invoice.pdf", "invoice.pdf"),
        ("../../etc/passwd.pdf", "passwd.pdf"),
        ("C:\\Users\\Ali\\Bank May.pdf", "Bank May.pdf"),
        ("  rasid\x00\x07.pdf  ", "rasid.pdf"),
        ("فاتورة-۲۰۲۶.pdf", "فاتورة-۲۰۲۶.pdf"),
    ],
)
def test_file_name_is_reduced_to_a_safe_base_name(raw: str, clean: str) -> None:
    assert clean_file_name(raw) == clean


@pytest.mark.parametrize("raw", ["", "   ", "../", "...", "a/" + "x" * 201 + ".pdf"])
def test_unusable_file_names_are_refused(raw: str) -> None:
    with pytest.raises(FileNameError):
        clean_file_name(raw)


@given(st.text(max_size=300))
def test_clean_names_never_contain_separators_or_controls(raw: str) -> None:
    try:
        name = clean_file_name(raw)
    except FileNameError:
        return
    assert "/" not in name and "\\" not in name
    assert all(ord(ch) >= 32 and ord(ch) != 127 for ch in name)
    assert 1 <= len(name) <= 200


def test_extension_must_match_the_declared_type() -> None:
    check_extension("Statement.PDF", "application/pdf")
    check_extension("photo.jpeg", "image/jpeg")
    with pytest.raises(FileNameError):
        check_extension("invoice.png", "application/pdf")
    with pytest.raises(FileNameError):
        check_extension("setup.exe", "application/x-msdownload")


# ---------------------------------------------------------------------------- content sniffing
@pytest.mark.parametrize(
    ("content_type", "head"),
    [
        ("application/pdf", PDF),
        ("application/pdf", b"\xef\xbb\xbf" + PDF),
        ("image/png", PNG),
        ("image/jpeg", b"\xff\xd8\xff\xe0" + b"\x00" * 8),
        ("image/tiff", b"II*\x00" + b"\x00" * 8),
        ("image/tiff", b"MM\x00*" + b"\x00" * 8),
        ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", XLSX),
        ("text/csv", b"date,description,amount\n2026-01-31,Rent,1000.00\n"),
        ("text/csv", "تاریخ,رقم\n".encode()),
    ],
)
def test_real_content_matches_its_type(content_type: str, head: bytes) -> None:
    assert content_matches(content_type, head)


@pytest.mark.parametrize(
    ("content_type", "head"),
    [
        ("application/pdf", PNG),
        ("application/pdf", b"MZ\x90\x00 an executable"),
        ("image/png", PDF),
        ("image/jpeg", PNG),
        ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", PDF),
        ("text/csv", b"<!DOCTYPE html><script>alert(1)</script>"),
        ("text/csv", b"<svg onload=alert(1)>"),
        ("text/csv", b"a,b\x00c"),
        ("text/csv", b""),
        ("application/x-msdownload", b"MZ"),
    ],
)
def test_disguised_content_is_detected(content_type: str, head: bytes) -> None:
    assert not content_matches(content_type, head)


def test_allowlist_matches_the_database_check() -> None:
    # Migration 0013 lists the same six types in ck_documents_content_type.
    assert set(ALLOWED) == {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/tiff",
        "text/csv",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }


# ---------------------------------------------------------------------------- storage helpers
def test_keys_are_tenant_scoped() -> None:
    import uuid

    t, d = uuid.uuid4(), uuid.uuid4()
    assert incoming_key(t, d) == f"t/{t}/incoming/{d}"
    assert document_key(t, d) == f"t/{t}/documents/{d}"


def test_download_name_is_always_an_attachment_and_safely_quoted() -> None:
    header = content_disposition('Bank "May"; 2026 فاتورة.pdf')
    assert header.startswith("attachment; ")
    fallback = header.split('filename="', 1)[1].split('"', 1)[0]
    assert '"' not in fallback and ";" not in fallback
    assert "filename*=UTF-8''Bank%20%22May%22%3B%202026%20" in header


# ---------------------------------------------------------------------------- clamd client
@pytest.mark.parametrize(
    ("reply", "verdict", "info"),
    [
        ("stream: OK", "clean", None),
        ("stream: Eicar-Test-Signature FOUND", "infected", "Eicar-Test-Signature"),
        ("stream: Win.Trojan.Agent-123 FOUND\n", "infected", "Win.Trojan.Agent-123"),
        ("INSTREAM size limit exceeded. ERROR", "error", "INSTREAM size limit exceeded. ERROR"),
        ("", "error", "empty reply"),
        ("stream: OKAY", "error", "OKAY"),
    ],
)
def test_reply_parsing_is_fail_closed(reply: str, verdict: str, info: str | None) -> None:
    assert parse_reply(reply) == (verdict, info)


class _FakeClamd:
    """[MOCK] speaks just enough of clamd's protocol to test the client's framing."""

    def __init__(self, reply: bytes) -> None:
        self.reply = reply
        self.received = bytearray()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _read(self, conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            part = conn.recv(n - len(buf))
            if not part:
                raise EOFError
            buf += part
        return bytes(buf)

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn:
                cmd = bytearray()
                while not cmd.endswith(b"\x00"):
                    cmd += self._read(conn, 1)
                if cmd == b"zVERSION\x00":
                    conn.sendall(b"ClamAV 1.4.1/27500/Thu Dec 18 2026\x00")
                    continue
                while True:
                    (size,) = struct.unpack("!I", self._read(conn, 4))
                    if size == 0:
                        break
                    self.received += self._read(conn, size)
                conn.sendall(self.reply)

    def close(self) -> None:
        self.server.close()


@pytest.fixture
def clamd_ok() -> Iterator[_FakeClamd]:
    fake = _FakeClamd(b"stream: OK\x00")
    yield fake
    fake.close()


def test_scan_streams_hashes_and_samples_in_one_pass(clamd_ok: _FakeClamd) -> None:
    data = PDF + bytes(range(256)) * 1000
    scanner = ClamdScanner("127.0.0.1", clamd_ok.port, timeout=5, chunk_size=4096)
    result = scanner.scan(iter([data[:100_000], data[100_000:]]))
    assert result.verdict == "clean"
    assert result.engine.startswith("ClamAV 1.4.1")
    assert result.sha256 == hashlib.sha256(data).hexdigest()
    assert result.size == len(data)
    assert result.head == data[:8192]
    assert bytes(clamd_ok.received) == data  # every byte reached the scanner, in order


def test_infected_reply_is_reported_with_its_signature() -> None:
    fake = _FakeClamd(b"stream: Eicar-Test-Signature FOUND\x00")
    try:
        result = ClamdScanner("127.0.0.1", fake.port, timeout=5).scan([b"anything"])
    finally:
        fake.close()
    assert result.verdict == "infected"
    assert result.signature == "Eicar-Test-Signature"


def test_unreachable_scanner_is_an_error_not_clean() -> None:
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    with pytest.raises(ScannerUnavailableError):
        ClamdScanner("127.0.0.1", port, timeout=1).scan([b"data"])
