"""Google Document AI OCR engine (ADR-0010, DEC-09): config, request, retries, parsing.

No network: every test injects a fake transport and token provider.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from azinco_worker.ocr import DocAiConfig, GoogleDocumentAiEngine, OcrError, read_fields
from azinco_worker.ocr.google_docai import DEFAULT_LOCATION, parse_document

TOKEN = "test-token-not-a-secret"  # noqa: S105 - fixed fake value for the fake transport


def _cfg(**overrides: Any) -> DocAiConfig:
    values: dict[str, Any] = {"project_id": "azinco-dev", "processor_id": "abc123"}
    values.update(overrides)
    return DocAiConfig(**values)


def _segment(start: int, end: int) -> dict[str, Any]:
    # The REST API sends int64 values as strings; startIndex is omitted when it is 0.
    seg: dict[str, Any] = {"endIndex": str(end)}
    if start:
        seg["startIndex"] = str(start)
    return seg


def _document(text: str, page_words: list[list[str]]) -> dict[str, Any]:
    """Build a Document with one token per word (located in `text`), normalised boxes."""
    pages = []
    cursor = 0
    for n, words in enumerate(page_words, start=1):
        tokens = []
        for i, word in enumerate(words):
            start = text.index(word, cursor)
            cursor = start + len(word)
            x = 0.1 + 0.1 * i
            tokens.append(
                {
                    "layout": {
                        "textAnchor": {"textSegments": [_segment(start, cursor)]},
                        "confidence": 0.97,
                        "boundingPoly": {
                            "normalizedVertices": [
                                {"x": x, "y": 0.2},
                                {"x": x + 0.05, "y": 0.2},
                                {"x": x + 0.05, "y": 0.23},
                                {"x": x, "y": 0.23},
                            ]
                        },
                    }
                }
            )
        pages.append(
            {"pageNumber": n, "dimension": {"width": 1240, "height": 1754}, "tokens": tokens}
        )
    return {"text": text, "pages": pages}


class FakeTransport:
    def __init__(self, responses: list[tuple[int, bytes]]):
        self.responses = list(responses)
        self.calls: list[tuple[str, bytes, dict[str, str], float]] = []

    def __call__(
        self, url: str, body: bytes, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes]:
        self.calls.append((url, body, dict(headers), timeout))
        return self.responses.pop(0)


def _ok(document: dict[str, Any]) -> tuple[int, bytes]:
    return 200, json.dumps({"document": document}).encode()


def _engine(
    transport: FakeTransport, sleeps: list[float] | None = None, **cfg: Any
) -> GoogleDocumentAiEngine:
    record = sleeps if sleeps is not None else []
    return GoogleDocumentAiEngine(
        _cfg(**cfg), token_provider=lambda: TOKEN, transport=transport, sleep=record.append
    )


# ---------- configuration ----------


def test_default_location_is_the_hosting_region() -> None:
    assert DEFAULT_LOCATION == "europe-west2"
    assert _cfg().endpoint == (
        "https://europe-west2-documentai.googleapis.com/v1/"
        "projects/azinco-dev/locations/europe-west2/processors/abc123:process"
    )


def test_endpoint_pins_processor_version() -> None:
    cfg = _cfg(location="eu", processor_version="pretrained-ocr-v2.1-2024-08-07")
    assert cfg.endpoint.startswith("https://eu-documentai.googleapis.com/v1/")
    assert cfg.endpoint.endswith(
        "/processors/abc123/processorVersions/pretrained-ocr-v2.1-2024-08-07:process"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"location": "us-east1"},
        {"location": "eu-west-2"},  # AWS-style name is not a Document AI location
        {"project_id": "Bad_Project"},
        {"processor_id": "../x"},
        {"processor_version": "v1/../../x"},
        {"language_hints": ("urdu language",)},
        {"timeout": 0},
        {"max_attempts": 9},
    ],
)
def test_invalid_config_is_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(OcrError):
        _cfg(**overrides)


def test_from_env_requires_ids_and_defaults_location() -> None:
    with pytest.raises(OcrError, match="AZINCO_DOCAI_PROJECT_ID"):
        DocAiConfig.from_env({"AZINCO_DOCAI_PROCESSOR_ID": "abc123"})
    cfg = DocAiConfig.from_env(
        {
            "AZINCO_DOCAI_PROJECT_ID": "azinco-dev",
            "AZINCO_DOCAI_PROCESSOR_ID": "abc123",
            "AZINCO_DOCAI_LOCATION": "",
            "AZINCO_DOCAI_LANGUAGE_HINTS": "ur, en",
        }
    )
    assert cfg.location == "europe-west2"
    assert cfg.language_hints == ("ur", "en")
    assert cfg.processor_version is None


# ---------- request ----------


def test_recognize_sends_image_and_hints_and_maps_result() -> None:
    text = "Invoice No: INV-1001\nTotal: PKR 1500.00\n"
    doc = _document(text, [["Invoice", "INV-1001"], ["1500.00"]])
    transport = FakeTransport([_ok(doc)])
    image = b"\x89PNG fake page"

    result = _engine(transport, language_hints=("ur", "en")).recognize(image)

    url, body, headers, timeout = transport.calls[0]
    assert url.endswith("/processors/abc123:process")
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert timeout == 60.0
    sent = json.loads(body)
    assert base64.b64decode(sent["rawDocument"]["content"]) == image
    assert sent["rawDocument"]["mimeType"] == "image/png"
    assert sent["processOptions"]["ocrConfig"]["hints"]["languageHints"] == ["ur", "en"]

    assert result.engine_id == "google-docai:europe-west2"
    assert result.text == text.strip()
    assert result.pages == 2
    assert [(w.text, w.page) for w in result.words] == [
        ("Invoice", 1),
        ("INV-1001", 1),
        ("1500.00", 2),
    ]
    assert all(w.confidence == 0.97 for w in result.words)


def test_no_hints_means_no_process_options() -> None:
    transport = FakeTransport([_ok(_document("A", [["A"]]))])
    _engine(transport).recognize(b"img")
    assert "processOptions" not in json.loads(transport.calls[0][1])


def test_result_text_feeds_the_field_reader() -> None:
    text = "Invoice No: INV-1001\nDate: 05/11/2026\nTotal: PKR 1500.00"
    transport = FakeTransport([_ok(_document(text, [["Invoice"]]))])
    result = _engine(transport).recognize(b"img")
    assert read_fields(result.text) == read_fields(text)


def test_empty_or_oversized_image_is_refused_without_a_call() -> None:
    transport = FakeTransport([])
    engine = _engine(transport)
    with pytest.raises(OcrError, match="empty"):
        engine.recognize(b"")
    with pytest.raises(OcrError, match="limit"):
        engine.recognize(b"x" * (20 * 1024 * 1024 + 1))
    assert transport.calls == []


# ---------- errors and retries ----------


def test_transient_errors_are_retried_with_backoff() -> None:
    doc = _document("A", [["A"]])
    transport = FakeTransport([(503, b"{}"), (429, b"{}"), _ok(doc)])
    sleeps: list[float] = []
    result = _engine(transport, sleeps).recognize(b"img")
    assert len(transport.calls) == 3
    assert sleeps == [1.0, 2.0]
    assert result.text == "A"


def test_retries_stop_at_max_attempts() -> None:
    transport = FakeTransport([(503, b"{}")] * 3)
    with pytest.raises(OcrError, match="HTTP 503"):
        _engine(transport).recognize(b"img")
    assert len(transport.calls) == 3


def test_client_error_is_not_retried_and_hides_the_token() -> None:
    body = json.dumps({"error": {"status": "PERMISSION_DENIED", "message": "no access"}}).encode()
    transport = FakeTransport([(403, body)])
    with pytest.raises(OcrError) as caught:
        _engine(transport).recognize(b"img")
    assert len(transport.calls) == 1
    assert "PERMISSION_DENIED" in str(caught.value)
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize("payload", [b"not json", b"[]", b'{"humanReviewStatus": {}}'])
def test_bad_response_is_an_error(payload: bytes) -> None:
    with pytest.raises(OcrError):
        _engine(FakeTransport([(200, payload)])).recognize(b"img")


# ---------- document parsing ----------


def test_absolute_vertices_are_normalised_and_missing_coordinates_are_zero() -> None:
    doc = {
        "text": "Total 10",
        "pages": [
            {
                "dimension": {"width": 1000, "height": 2000},
                "tokens": [
                    {
                        "layout": {
                            "textAnchor": {"textSegments": [{"endIndex": "6"}]},
                            "boundingPoly": {
                                "vertices": [{"y": 100}, {"x": 200, "y": 100}, {"x": 200, "y": 300}]
                            },
                        }
                    }
                ],
            }
        ],
    }
    _, words, pages = parse_document(doc)
    assert pages == 1
    (word,) = words
    assert word.text == "Total"
    assert word.page == 1
    assert (word.bbox.x, word.bbox.y, word.bbox.w, word.bbox.h) == pytest.approx(
        (0.0, 0.05, 0.2, 0.1)
    )
    assert word.confidence is None


def test_tokens_without_text_or_box_are_skipped() -> None:
    doc = {
        "text": "A \n",
        "pages": [
            {
                "tokens": [
                    {
                        "layout": {
                            "textAnchor": {"textSegments": [{"startIndex": "1", "endIndex": "3"}]}
                        }
                    },
                    {"layout": {"textAnchor": {"textSegments": [{"endIndex": "1"}]}}},
                ]
            }
        ],
    }
    _, words, _ = parse_document(doc)
    assert words == ()


@pytest.mark.parametrize(
    "doc",
    [
        {
            "text": "AB",
            "pages": [
                {"tokens": [{"layout": {"textAnchor": {"textSegments": [{"endIndex": "9"}]}}}]}
            ],
        },
        {
            "text": "AB",
            "pages": [
                {"tokens": [{"layout": {"textAnchor": {"textSegments": [{"endIndex": "x"}]}}}]}
            ],
        },
        {"text": 5, "pages": []},
        {"text": "AB", "pages": ["page"]},
        {"text": "AB", "pages": [{"tokens": ["token"]}]},
    ],
)
def test_malformed_documents_are_rejected(doc: dict[str, Any]) -> None:
    with pytest.raises(OcrError):
        parse_document(doc)


def test_urdu_text_is_kept_as_returned() -> None:
    text = "کل رقم: PKR 162575.32"
    doc = _document(text, [["کل"]])
    result_text, words, _ = parse_document(doc)
    assert result_text == text
    assert words[0].text == "کل"


coordinate = st.one_of(st.none(), st.floats(min_value=-5, max_value=5, allow_nan=False))


@given(st.lists(st.fixed_dictionaries({"x": coordinate, "y": coordinate}), min_size=1, max_size=6))
def test_boxes_always_stay_inside_the_page(vertices: list[dict[str, float | None]]) -> None:
    clean = [{k: v for k, v in p.items() if v is not None} for p in vertices]
    doc = {
        "text": "W",
        "pages": [
            {
                "tokens": [
                    {
                        "layout": {
                            "textAnchor": {"textSegments": [{"endIndex": "1"}]},
                            "boundingPoly": {"normalizedVertices": clean},
                        }
                    }
                ]
            }
        ],
    }
    _, words, _ = parse_document(doc)
    for w in words:
        for value in (
            w.bbox.x,
            w.bbox.y,
            w.bbox.w,
            w.bbox.h,
            w.bbox.x + w.bbox.w,
            w.bbox.y + w.bbox.h,
        ):
            assert 0.0 <= value <= 1.0 + 1e-9
