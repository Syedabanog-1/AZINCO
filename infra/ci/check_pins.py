"""Supply-chain pin check (Phase 0 security checklist: "CI supply chain — digest pinning").

Fails when:
* a GitHub Actions `uses:` reference is not pinned to a full 40-character commit SHA;
* a third-party container image (compose `image:`, Dockerfile `FROM`, or `S3_IMAGE` in
  `.env.example`) is not pinned with `@sha256:<64 hex>`.

Images built by this repository (`azinco-*`) and multi-stage aliases (`FROM base`) are exempt.
Run from the repository root: `python infra/ci/check_pins.py`.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

SHA_RE = re.compile(r"@[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
USES_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)", re.MULTILINE)
IMAGE_RE = re.compile(r"^\s*image:\s*([^\s#]+)", re.MULTILINE)
FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)", re.MULTILINE | re.IGNORECASE)
ENV_IMAGE_RE = re.compile(r"^(S3_IMAGE)=([^\s#]+)", re.MULTILINE)
VAR_DEFAULT_RE = re.compile(r"^\$\{[A-Z0-9_]+:-(.+)\}$")


SKIP_DIRS = {
    "node_modules",
    ".git",
    ".next",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
}


def find_dockerfiles(root: Path) -> list[Path]:
    """All Dockerfiles in the repo, without descending into dependency or cache folders."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if "Dockerfile" in filenames:
            found.append(Path(dirpath) / "Dockerfile")
    return sorted(found)


def _image_ref(raw: str) -> str | None:
    """Return the image reference to check, or None if it is exempt."""
    m = VAR_DEFAULT_RE.match(raw)
    ref = m.group(1) if m else raw
    if ref.startswith("${"):
        return None  # fully variable, checked via .env.example
    name = ref.split("@")[0].split(":")[0]
    if name.startswith("azinco-"):
        return None  # built by this repo
    return ref


def check_text_uses(text: str, origin: str) -> list[str]:
    errors = []
    for ref in USES_RE.findall(text):
        if ref.startswith("./"):
            continue  # local action
        if not SHA_RE.search(ref):
            errors.append(f"{origin}: action not pinned to a commit SHA: {ref}")
    return errors


def check_text_images(text: str, origin: str, *, dockerfile: bool = False) -> list[str]:
    errors = []
    refs = FROM_RE.findall(text) if dockerfile else IMAGE_RE.findall(text)
    stages = (
        {m.lower() for m in re.findall(r"\bAS\s+(\S+)", text, re.IGNORECASE)}
        if dockerfile
        else set()
    )
    for raw in refs:
        if raw.lower() in stages:
            continue
        ref = _image_ref(raw)
        if ref is not None and not DIGEST_RE.search(ref):
            errors.append(f"{origin}: image not pinned to a digest: {ref}")
    return errors


def check_env(text: str, origin: str) -> list[str]:
    return [
        f"{origin}: {key} not pinned to a digest: {ref}"
        for key, ref in ENV_IMAGE_RE.findall(text)
        if not DIGEST_RE.search(ref)
    ]


def run(root: Path) -> list[str]:
    errors: list[str] = []
    for wf in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        errors += check_text_uses(wf.read_text(encoding="utf-8"), str(wf.relative_to(root)))
    compose = root / "infra" / "docker" / "compose.yml"
    errors += check_text_images(compose.read_text(encoding="utf-8"), str(compose.relative_to(root)))
    for df in find_dockerfiles(root):
        errors += check_text_images(
            df.read_text(encoding="utf-8"), str(df.relative_to(root)), dockerfile=True
        )
    env = root / ".env.example"
    if env.exists():
        errors += check_env(env.read_text(encoding="utf-8"), ".env.example")
    return errors


def main() -> int:
    errors = run(Path.cwd())
    for e in errors:
        print(f"::error::{e}")
    if errors:
        print(
            f"{len(errors)} unpinned reference(s). Run `python infra/ci/pin_images.py` for images."
        )
        return 1
    print("All actions and third-party images are pinned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
