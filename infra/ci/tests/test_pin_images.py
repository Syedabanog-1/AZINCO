from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[1] / "pin_images.py"
_spec = importlib.util.spec_from_file_location("pin_images", _PATH)
assert _spec and _spec.loader
pi = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pi)

DIG = "sha256:" + "c" * 64


@pytest.fixture(autouse=True)
def fake_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pi, "digest", lambda ref: DIG)


def test_rewrites_compose_dockerfile_and_env(tmp_path: Path) -> None:
    compose = tmp_path / "compose.yml"
    compose.write_text(
        "    image: redis:7-alpine\n    image: azinco-api:dev\n"
        "    image: ${S3_IMAGE:-cgr.dev/chainguard/minio:latest}\n",
        encoding="utf-8",
    )
    assert pi.pin_file(compose)
    out = compose.read_text(encoding="utf-8")
    assert f"redis:7-alpine@{DIG}" in out
    assert "azinco-api:dev\n" in out
    assert f"${{S3_IMAGE:-cgr.dev/chainguard/minio:latest@{DIG}}}" in out

    df = tmp_path / "Dockerfile"
    df.write_text("FROM python:3.12-slim AS base\nFROM base AS runtime\n", encoding="utf-8")
    assert pi.pin_file(df)
    assert (
        df.read_text(encoding="utf-8")
        == f"FROM python:3.12-slim@{DIG} AS base\nFROM base AS runtime\n"
    )

    env = tmp_path / ".env.example"
    env.write_text("S3_IMAGE=cgr.dev/chainguard/minio:latest\nOTHER=1\n", encoding="utf-8")
    assert pi.pin_file(env)
    assert env.read_text(encoding="utf-8").startswith(
        f"S3_IMAGE=cgr.dev/chainguard/minio:latest@{DIG}\n"
    )


def test_repinning_replaces_old_digest(tmp_path: Path) -> None:
    f = tmp_path / "compose.yml"
    f.write_text(f"    image: redis:7-alpine@sha256:{'d' * 64}\n", encoding="utf-8")
    pi.pin_file(f)
    assert f.read_text(encoding="utf-8") == f"    image: redis:7-alpine@{DIG}\n"
