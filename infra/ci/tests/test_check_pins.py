from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).parents[1] / "check_pins.py"
_spec = importlib.util.spec_from_file_location("check_pins", _PATH)
assert _spec and _spec.loader
cp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cp)

SHA = "a" * 40
DIG = "sha256:" + "b" * 64


def test_actions_must_use_full_sha() -> None:
    assert cp.check_text_uses("      - uses: actions/checkout@v6\n", "wf")
    assert not cp.check_text_uses(f"      - uses: actions/checkout@{SHA} # v6.1.0\n", "wf")
    assert not cp.check_text_uses("      - uses: ./local-action\n", "wf")


def test_compose_images_need_digest_except_own_and_variables() -> None:
    text = (
        "    image: redis:7-alpine\n"
        f"    image: postgres:16@{DIG}\n"
        "    image: azinco-api:dev\n"
        "    image: ${S3_IMAGE:-cgr.dev/chainguard/minio:latest}\n"
        f"    image: ${{S3_IMAGE:-cgr.dev/chainguard/minio:latest@{DIG}}}\n"
    )
    errors = cp.check_text_images(text, "compose")
    assert len(errors) == 2
    assert "redis:7-alpine" in errors[0]
    assert "minio:latest" in errors[1]


def test_dockerfile_stage_aliases_are_exempt() -> None:
    text = (
        f"FROM python:3.12-slim@{DIG} AS base\nFROM base AS runtime\nFROM node:22-alpine AS build\n"
    )
    errors = cp.check_text_images(text, "Dockerfile", dockerfile=True)
    assert errors == ["Dockerfile: image not pinned to a digest: node:22-alpine"]


def test_env_example_image() -> None:
    assert cp.check_env("S3_IMAGE=cgr.dev/chainguard/minio:latest\n", "env")
    assert not cp.check_env(f"S3_IMAGE=cgr.dev/chainguard/minio:latest@{DIG}\n", "env")
