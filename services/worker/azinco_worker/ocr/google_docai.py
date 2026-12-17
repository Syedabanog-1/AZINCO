"""Google Cloud Document AI OCR engine (ADR-0010, DEC-09). [SANDBOX]

Sends one page image to the Enterprise Document OCR processor over the REST API and maps the
returned Document to the shared `OcrResult`: reading-order text plus word boxes normalised to the
page, which the evidence links need (BS §7.3(3); project principle 3).

Rules for this engine:

* **Synthetic data only** until counsel has reviewed the data-processing terms (GAP-LEG-03). The
  trial CLI only reads golden sets; no client document may be sent before that review.
* **Processing location** defaults to ``europe-west2`` (London), the hosting region (ADR-0013).
* **Credentials** come from Application Default Credentials (``GOOGLE_APPLICATION_CREDENTIALS``
  pointing to a key file kept outside the repository, or workload identity). Tokens are never
  logged and never included in error messages.
* **The response is data.** Nothing in it is executed or treated as an instruction (BS §12).
* OCR confidence is the processor's own score; it is not calibrated (BS §7.4) and no figure is
  taken from this engine as authoritative (BS §8.1).
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

from azinco_worker.ocr.engines import OcrError
from azinco_worker.ocr.model import BBox, OcrResult, Word

# Locations where Google lists the Document AI OCR processor (checked 2026-11-30):
# https://docs.cloud.google.com/document-ai/docs/regions
LOCATIONS = frozenset(
    {
        "us",
        "eu",
        "europe-west2",
        "europe-west3",
        "asia-south1",
        "asia-southeast1",
        "australia-southeast1",
        "northamerica-northeast1",
    }
)
DEFAULT_LOCATION = "europe-west2"  # ADR-0013: process in the hosting region (London)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # inline request limit we accept; larger pages are refused

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?")

ENV_PROJECT = "AZINCO_DOCAI_PROJECT_ID"
ENV_LOCATION = "AZINCO_DOCAI_LOCATION"
ENV_PROCESSOR = "AZINCO_DOCAI_PROCESSOR_ID"
ENV_VERSION = "AZINCO_DOCAI_PROCESSOR_VERSION"
ENV_HINTS = "AZINCO_DOCAI_LANGUAGE_HINTS"


@dataclass(frozen=True)
class DocAiConfig:
    """Where to send requests. Holds identifiers only — never credentials."""

    project_id: str
    processor_id: str
    location: str = DEFAULT_LOCATION
    processor_version: str | None = None
    language_hints: tuple[str, ...] = ()
    timeout: float = 60.0
    max_attempts: int = 3

    def __post_init__(self) -> None:
        if self.location not in LOCATIONS:
            raise OcrError(f"unsupported Document AI location {self.location!r}")
        for name, value in (("project_id", self.project_id), ("processor_id", self.processor_id)):
            if not _ID.fullmatch(value):
                raise OcrError(f"invalid {name}: use lower-case letters, digits and '-'")
        if self.processor_version is not None and not _VERSION.fullmatch(self.processor_version):
            raise OcrError("invalid processor_version")
        for hint in self.language_hints:
            if not _LANG.fullmatch(hint):
                raise OcrError(f"invalid language hint {hint!r} (BCP-47, e.g. 'ur' or 'en')")
        if not 0 < self.timeout <= 300:
            raise OcrError("timeout must be between 0 and 300 seconds")
        if not 1 <= self.max_attempts <= 5:
            raise OcrError("max_attempts must be between 1 and 5")

    @property
    def endpoint(self) -> str:
        name = (
            f"projects/{self.project_id}/locations/{self.location}/processors/{self.processor_id}"
        )
        if self.processor_version:
            name += f"/processorVersions/{self.processor_version}"
        return f"https://{self.location}-documentai.googleapis.com/v1/{name}:process"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> DocAiConfig:
        missing = [k for k in (ENV_PROJECT, ENV_PROCESSOR) if not env.get(k, "").strip()]
        if missing:
            raise OcrError(f"missing settings: {', '.join(missing)} (see .env.example)")
        hints = tuple(h.strip() for h in env.get(ENV_HINTS, "").split(",") if h.strip())
        version = env.get(ENV_VERSION, "").strip() or None
        return cls(
            project_id=env[ENV_PROJECT].strip(),
            processor_id=env[ENV_PROCESSOR].strip(),
            location=env.get(ENV_LOCATION, "").strip() or DEFAULT_LOCATION,
            processor_version=version,
            language_hints=hints,
        )


class Transport(Protocol):
    """POST `body` to `url`; return (HTTP status, response body). Raises OcrError on no answer."""

    def __call__(
        self, url: str, body: bytes, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes]: ...


TokenProvider = Callable[[], str]


def urllib_transport(
    url: str, body: bytes, headers: Mapping[str, str], timeout: float
) -> tuple[int, bytes]:
    if not url.startswith("https://"):
        raise OcrError("refusing a non-HTTPS Document AI URL")
    request = urllib.request.Request(  # noqa: S310 - scheme checked above (https only)
        url, data=body, headers=dict(headers), method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https only
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OcrError(f"Document AI request failed: {type(exc).__name__}") from exc


def adc_token_provider() -> TokenProvider:
    """Access tokens from Application Default Credentials (needs the `gcp` extra)."""
    try:
        import google.auth
        import google.auth.exceptions
        from google.auth.transport.requests import Request
    except ImportError as exc:
        raise OcrError("google-auth is not installed: pip install 'azinco-worker[gcp]'") from exc
    try:
        credentials, _ = google.auth.default(scopes=[SCOPE])
    except google.auth.exceptions.DefaultCredentialsError as exc:
        raise OcrError("no Google Application Default Credentials found") from exc

    def token() -> str:
        if not credentials.valid:
            # google-auth's refresh() is untyped; the cast keeps mypy strict with or without the
            # optional `gcp` extra installed.
            refresh = cast(Callable[[Any], None], credentials.refresh)
            try:
                refresh(Request())
            except google.auth.exceptions.GoogleAuthError as exc:
                raise OcrError("could not refresh Google credentials") from exc
        value = credentials.token
        if not isinstance(value, str) or not value:
            raise OcrError("Google credentials returned no access token")
        return value

    return token


class GoogleDocumentAiEngine:
    """[SANDBOX] Enterprise Document OCR processor behind the `OcrEngine` protocol."""

    engine_id = "google-docai"

    def __init__(
        self,
        config: DocAiConfig,
        token_provider: TokenProvider | None = None,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        mime_type: str = "image/png",
    ):
        if mime_type not in {"image/png", "image/jpeg", "image/tiff", "application/pdf"}:
            raise OcrError(f"unsupported mime type {mime_type!r}")
        self._cfg = config
        self._token = token_provider or adc_token_provider()
        self._post: Transport = transport or urllib_transport
        self._sleep = sleep
        self._mime = mime_type
        self.version = config.processor_version or "processor-default-version"

    def recognize(self, image: bytes) -> OcrResult:
        if not image:
            raise OcrError("empty image")
        if len(image) > MAX_IMAGE_BYTES:
            raise OcrError("image larger than the inline request limit")
        payload = self._send(json.dumps(self._request_body(image)).encode("utf-8"))
        try:
            data = json.loads(payload)
        except ValueError as exc:
            raise OcrError("Document AI returned invalid JSON") from exc
        document = data.get("document") if isinstance(data, dict) else None
        if not isinstance(document, dict):
            raise OcrError("Document AI response has no document")
        text, words, pages = parse_document(document)
        return OcrResult(
            engine_id=f"{self.engine_id}:{self._cfg.location}",
            engine_version=self.version,
            text=text,
            words=words,
            pages=pages,
        )

    def _request_body(self, image: bytes) -> dict[str, Any]:
        body: dict[str, Any] = {
            "rawDocument": {
                "content": base64.b64encode(image).decode("ascii"),
                "mimeType": self._mime,
            }
        }
        if self._cfg.language_hints:
            body["processOptions"] = {
                "ocrConfig": {"hints": {"languageHints": list(self._cfg.language_hints)}}
            }
        return body

    def _send(self, body: bytes) -> bytes:
        attempts = self._cfg.max_attempts
        for attempt in range(1, attempts + 1):
            headers = {
                "Authorization": f"Bearer {self._token()}",
                "Content-Type": "application/json; charset=utf-8",
            }
            status, payload = self._post(self._cfg.endpoint, body, headers, self._cfg.timeout)
            if status == 200:
                return payload
            if status in RETRY_STATUSES and attempt < attempts:
                self._sleep(float(min(2 ** (attempt - 1), 8)))
                continue
            raise OcrError(f"Document AI HTTP {status}: {_error_message(payload)}")
        raise OcrError("Document AI: no attempts made")  # unreachable: max_attempts >= 1


def _error_message(payload: bytes) -> str:
    try:
        error = json.loads(payload).get("error", {})
        message = f"{error.get('status', '')} {error.get('message', '')}".strip()
    except (ValueError, AttributeError):
        message = ""
    return (message or "no error details")[:200]


def parse_document(document: Mapping[str, Any]) -> tuple[str, tuple[Word, ...], int]:
    """Map a Document AI `Document` (JSON) to text, normalised word boxes and page count."""
    text = document.get("text", "")
    pages = document.get("pages") or []
    if not isinstance(text, str) or not isinstance(pages, list):
        raise OcrError("malformed Document AI document")
    words: list[Word] = []
    for index, page in enumerate(pages, start=1):
        if not isinstance(page, dict):
            raise OcrError("malformed Document AI page")
        number = _positive_int(page.get("pageNumber"), default=index)
        dimension = page.get("dimension") or {}
        width = _number(dimension.get("width"))
        height = _number(dimension.get("height"))
        for token in page.get("tokens") or []:
            if not isinstance(token, dict):
                raise OcrError("malformed Document AI token")
            layout = token.get("layout") or {}
            token_text = _anchor_text(text, layout.get("textAnchor")).strip()
            if not token_text:
                continue
            bbox = _bbox(layout.get("boundingPoly"), width, height)
            if bbox is None:
                continue
            words.append(
                Word(
                    text=token_text,
                    page=number,
                    bbox=bbox,
                    confidence=_unit(layout.get("confidence")),
                )
            )
    return text.strip(), tuple(words), max(len(pages), 1)


def _anchor_text(text: str, anchor: Any) -> str:
    if not isinstance(anchor, dict):
        return ""
    parts: list[str] = []
    for segment in anchor.get("textSegments") or []:
        if not isinstance(segment, dict):
            raise OcrError("malformed Document AI text segment")
        start = _index(segment.get("startIndex", 0))
        end = _index(segment.get("endIndex", 0))
        if not 0 <= start <= end <= len(text):
            raise OcrError("Document AI text anchor outside the document text")
        parts.append(text[start:end])
    return "".join(parts)


def _bbox(poly: Any, width: float | None, height: float | None) -> BBox | None:
    if not isinstance(poly, dict):
        return None
    points: Sequence[Any] = poly.get("normalizedVertices") or []
    scale_x = scale_y = 1.0
    if not points:
        points = poly.get("vertices") or []
        if not points or not width or not height:
            return None
        scale_x, scale_y = width, height
    if not all(isinstance(p, dict) for p in points):
        raise OcrError("malformed Document AI bounding polygon")
    xs = [_clamp((_number(p.get("x")) or 0.0) / scale_x) for p in points]
    ys = [_clamp((_number(p.get("y")) or 0.0) / scale_y) for p in points]
    x0, y0 = min(xs), min(ys)
    return BBox(x=x0, y=y0, w=_clamp(max(xs) - x0), h=_clamp(max(ys) - y0))


def _clamp(value: float) -> float:
    return min(max(value, 0.0), 1.0)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _unit(value: Any) -> float | None:
    number = _number(value)
    return round(number, 4) if number is not None and 0.0 <= number <= 1.0 else None


def _index(value: Any) -> int:
    # The REST API encodes int64 fields as JSON strings.
    if isinstance(value, bool):
        raise OcrError("invalid text index")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise OcrError("invalid text index") from exc


def _positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 1 else default
