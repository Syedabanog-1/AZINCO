"""Pin third-party container images to their current digest (developer machine, needs Docker).

Usage (repository root):  python infra/ci/pin_images.py
Resolves each `name:tag` with `docker buildx imagetools inspect` (multi-arch index digest, no
pull needed) and rewrites it as `name:tag@sha256:...` in infra/docker/compose.yml, every
Dockerfile, .env.example and (if present) .env. Already-pinned references are re-resolved, so the
same command also refreshes pins. Dependabot keeps them current afterwards.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path.cwd()
REF = r"(?P<ref>[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?)(?:@sha256:[0-9a-f]{64})?"
PATTERNS = [
    re.compile(r"(?m)^(?P<pre>\s*image:\s*(?:\$\{[A-Z0-9_]+:-)?)" + REF),
    re.compile(r"(?mi)^(?P<pre>\s*FROM\s+(?:--platform=\S+\s+)?)" + REF),
    re.compile(r"(?m)^(?P<pre>S3_IMAGE=)" + REF),
]
_cache: dict[str, str] = {}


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


def digest(ref: str) -> str:
    if ref not in _cache:
        out = subprocess.run(
            ["docker", "buildx", "imagetools", "inspect", ref],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        m = re.search(r"^Digest:\s+(sha256:[0-9a-f]{64})", out, re.MULTILINE)
        if not m:
            raise RuntimeError(f"no digest found for {ref}")
        _cache[ref] = m.group(1)
        print(f"  {ref} -> {_cache[ref]}")
    return _cache[ref]


def pin_file(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    stages = {s.lower() for s in re.findall(r"\bAS\s+(\S+)", text, re.IGNORECASE)}

    def repl(m: re.Match[str]) -> str:
        ref = m.group("ref")
        name = ref.split(":")[0]
        if name.startswith("azinco-") or ref.lower() in stages:
            return m.group(0)
        if ":" not in ref:
            ref += ":latest"
        return f"{m.group('pre')}{ref}@{digest(ref)}"

    new = text
    for pat in PATTERNS:
        new = pat.sub(repl, new)
    if new != text:
        path.write_bytes(new.encode("utf-8"))
        return True
    return False


def main() -> int:
    files = [ROOT / "infra/docker/compose.yml", ROOT / ".env.example", ROOT / ".env"]
    files += find_dockerfiles(ROOT)
    changed = []
    for f in files:
        if f.exists():
            print(f"{f.relative_to(ROOT)}")
            if pin_file(f):
                changed.append(f)
    print(f"Updated {len(changed)} file(s). Now run: python infra/ci/check_pins.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
