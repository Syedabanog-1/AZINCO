"""Virus scan through clamd's INSTREAM protocol (BS §4.2(4), §12; Step 1.2, ADR-0019).

The file is streamed from object storage straight into clamd in chunks; the API never holds a
whole file in memory and never writes it to disk. The same pass computes the server-side SHA-256
and keeps the first bytes for type sniffing, so every stored document is read exactly once.

Fail-closed: anything other than clamd's explicit "OK" (an error reply, a dropped connection, a
size-limit error) is never treated as clean.
"""

from __future__ import annotations

import hashlib
import socket
import struct
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from azinco_api.documents.filetypes import HEAD_BYTES

Verdict = Literal["clean", "infected", "error"]


class ScannerUnavailableError(Exception):
    """clamd could not be reached or stopped answering; the document stays unscanned."""


@dataclass(frozen=True, slots=True)
class ScanResult:
    verdict: Verdict
    signature: str | None  # the malware name clamd reported, for `infected`
    detail: str | None  # clamd's error text, for `error`
    engine: str  # e.g. "ClamAV 1.4.1/27490/Thu Dec 18 08:00:00 2026"
    sha256: str
    size: int
    head: bytes


def parse_reply(reply: str) -> tuple[Verdict, str | None]:
    """Interpret one INSTREAM reply line, e.g. `stream: OK` or `stream: Eicar-... FOUND`."""
    body = reply.strip().removeprefix("stream:").strip()
    if body == "OK":
        return "clean", None
    if body.endswith(" FOUND"):
        return "infected", body.removesuffix(" FOUND").strip() or "unknown"
    return "error", body or "empty reply"


class ClamdScanner:
    """A minimal clamd client (TCP). One connection per command; clamd closes it after replying."""

    def __init__(self, host: str, port: int, timeout: float, chunk_size: int = 64 * 1024) -> None:
        self._address = (host, port)
        self._timeout = timeout
        self._chunk = chunk_size

    def _connect(self) -> socket.socket:
        try:
            return socket.create_connection(self._address, timeout=self._timeout)
        except OSError as exc:
            raise ScannerUnavailableError(f"clamd unreachable: {exc.__class__.__name__}") from exc

    @staticmethod
    def _read_reply(sock: socket.socket) -> str:
        data = bytearray()
        while not data.endswith(b"\x00"):
            part = sock.recv(4096)
            if not part:
                break
            data += part
        return data.rstrip(b"\x00").decode("utf-8", "replace")

    def version(self) -> str:
        with self._connect() as sock:
            try:
                sock.sendall(b"zVERSION\x00")
                return self._read_reply(sock).strip() or "ClamAV (version unknown)"
            except OSError as exc:
                raise ScannerUnavailableError("clamd did not answer VERSION") from exc

    def scan(self, chunks: Iterable[bytes]) -> ScanResult:
        """Stream `chunks` to clamd; hash and sample them on the way."""
        engine = self.version()
        digest = hashlib.sha256()
        head = bytearray()
        size = 0
        with self._connect() as sock:
            try:
                sock.sendall(b"zINSTREAM\x00")
                for chunk in chunks:
                    for start in range(0, len(chunk), self._chunk):
                        piece = chunk[start : start + self._chunk]
                        digest.update(piece)
                        size += len(piece)
                        if len(head) < HEAD_BYTES:
                            head += piece[: HEAD_BYTES - len(head)]
                        sock.sendall(struct.pack("!I", len(piece)) + piece)
                sock.sendall(struct.pack("!I", 0))
                reply = self._read_reply(sock)
            except OSError as exc:
                # clamd closes the stream early when a size limit is hit; read why, if it said.
                try:
                    reply = self._read_reply(sock)
                except OSError:
                    reply = ""
                if not reply:
                    raise ScannerUnavailableError("clamd dropped the connection") from exc
        verdict, info = parse_reply(reply)
        return ScanResult(
            verdict=verdict,
            signature=info if verdict == "infected" else None,
            detail=info if verdict == "error" else None,
            engine=engine,
            sha256=digest.hexdigest(),
            size=size,
            head=bytes(head),
        )
