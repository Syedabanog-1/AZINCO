"""AES-256-GCM for Founder records, with a key used for nothing else (BS §12, ADR-0029).

The record kind and the Founder's user id are authenticated with the ciphertext, so a value copied
to another kind or another account does not decrypt.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

VERSION = "v1"
_NONCE = 12


class FounderKeyError(RuntimeError):
    """The key is missing, malformed, or not the one the value was encrypted with."""


def _cipher(key: SecretStr | None) -> AESGCM:
    if key is None:
        raise FounderKeyError("AZINCO_FOUNDER_DATA_KEY is not configured")
    try:
        raw = base64.urlsafe_b64decode(key.get_secret_value())
    except (binascii.Error, ValueError) as exc:
        raise FounderKeyError("AZINCO_FOUNDER_DATA_KEY is not valid base64") from exc
    if len(raw) != 32:
        raise FounderKeyError("AZINCO_FOUNDER_DATA_KEY must be 32 bytes, base64")
    return AESGCM(raw)


def _bound_to(kind: str, founder: uuid.UUID) -> bytes:
    return f"azinco:founder-record:{VERSION}:{kind}:{founder}".encode()


def encrypt(key: SecretStr | None, kind: str, founder: uuid.UUID, value: str) -> str:
    nonce = os.urandom(_NONCE)
    sealed = _cipher(key).encrypt(nonce, value.encode(), _bound_to(kind, founder))
    return f"{VERSION}:" + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


def decrypt(key: SecretStr | None, kind: str, founder: uuid.UUID, token: str) -> str:
    version, _, body = token.partition(":")
    if version != VERSION:
        raise FounderKeyError("unknown record format")
    raw = base64.urlsafe_b64decode(body)
    try:
        return _cipher(key).decrypt(raw[:_NONCE], raw[_NONCE:], _bound_to(kind, founder)).decode()
    except InvalidTag as exc:
        raise FounderKeyError("the record cannot be decrypted with the configured key") from exc


def normalise_registration_number(text: str) -> str | None:
    """Digits only: 13 (individual) or 7 to 8 (company or AOP, with or without check digit)."""
    digits = re.sub(r"[\s-]", "", text)
    return digits if re.fullmatch(r"[0-9]{13}|[0-9]{7,8}", digits) else None
