"""Import an official sanctions list file (Phase 1 Step 1.3d, ADR-0023).

A maintenance command, run like a migration with the owner role, never through the public API:

    python -m azinco_api.sanctions.importer \
        --source un_consolidated --file /data/sanctions/consolidated.xml --operator "Name"

One transaction: the file is parsed and checked in full first (a bad file changes nothing),
the previous ACTIVE import of the source is superseded and its entries removed, the new entries
and names are stored with their normalised words, and an audit event records the operator, the
file's SHA-256 and the counts. Importing the file that is already active changes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import asyncpg

from azinco_api.core.config import Settings
from azinco_api.sanctions.parsers import PARSERS, SanctionsFileError
from azinco_api.sanctions.screening import (
    NORMALISER_VERSION,
    ScreeningPack,
    load_screening_pack,
    normalise,
)

MAX_FILE_BYTES = 200 * 1024 * 1024


class ImportRefusedError(ValueError):
    """The file cannot be imported for this source."""


@dataclass(frozen=True)
class ImportResult:
    import_id: uuid.UUID
    source: str
    file_sha256: str
    generated_on: str
    entries: int
    names: int
    skipped: int
    unchanged: bool


async def import_list(
    conn: asyncpg.Connection,
    pack: ScreeningPack,
    source: str,
    raw: bytes,
    file_name: str,
    operator: str,
) -> ImportResult:
    src = pack.source(source)
    if src is None:
        raise ImportRefusedError(f"source '{source}' is not in the screening pack")
    if not raw or len(raw) > MAX_FILE_BYTES:
        raise ImportRefusedError("the file is empty or larger than 200 MB")
    operator = " ".join(operator.split())
    if not (2 <= len(operator) <= 160):
        raise ImportRefusedError("give the operator's name (2 to 160 characters)")
    digest = hashlib.sha256(raw).hexdigest()

    try:
        parsed = PARSERS[src.format](raw)
    except SanctionsFileError as exc:
        raise ImportRefusedError(str(exc)) from exc
    if parsed.source != source:
        raise ImportRefusedError(f"the file is a {parsed.source} file, not {source}")

    ignore = frozenset(pack.ignore_tokens)
    entry_rows: list[tuple[object, ...]] = []
    name_rows: list[tuple[object, ...]] = []
    import_id = uuid.uuid4()
    for e in parsed.entries:
        entry_id = uuid.uuid4()
        entry_rows.append(
            (
                entry_id,
                import_id,
                source,
                e.external_ref,
                e.entry_type,
                e.primary_name,
                e.reference,
                e.regime,
                e.listed_on,
                e.dates_of_birth,
                e.nationalities,
            )
        )
        for name in e.names:
            tokens = normalise(name, ignore)
            if tokens:
                name_rows.append((uuid.uuid4(), entry_id, import_id, name, tokens))

    async with conn.transaction():
        active = await conn.fetchrow(
            "SELECT id, file_sha256 FROM app.sanctions_list_imports "
            "WHERE source = $1 AND status = 'active' FOR UPDATE",
            source,
        )
        if active is not None and active["file_sha256"] == digest:
            counts = await conn.fetchrow(
                "SELECT generated_on, entry_count, name_count, cardinality(skipped_refs) AS s "
                "FROM app.sanctions_list_imports WHERE id = $1",
                active["id"],
            )
            if counts is None:  # the row was locked above; it cannot vanish
                raise ImportRefusedError("the active import disappeared")
            return ImportResult(
                active["id"],
                source,
                digest,
                counts["generated_on"].isoformat(),
                counts["entry_count"],
                counts["name_count"],
                counts["s"],
                unchanged=True,
            )
        if active is not None:
            await conn.execute(
                "UPDATE app.sanctions_list_imports SET status = 'superseded', "
                "superseded_at = clock_timestamp() WHERE id = $1",
                active["id"],
            )
            await conn.execute(
                "DELETE FROM app.sanctions_entries WHERE import_id = $1", active["id"]
            )
        await conn.execute(
            "INSERT INTO app.sanctions_list_imports (id, source, file_name, file_sha256, "
            "file_bytes, generated_on, entry_count, name_count, skipped_refs, "
            "normaliser_version, pack_sha256, imported_by) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)",
            import_id,
            source,
            Path(file_name).name[:200],
            digest,
            len(raw),
            parsed.generated_on,
            len(entry_rows),
            len(name_rows),
            parsed.skipped,
            NORMALISER_VERSION,
            pack.sha256,
            operator,
        )
        await conn.executemany(
            "INSERT INTO app.sanctions_entries (id, import_id, source, external_ref, entry_type, "
            "primary_name, reference, regime, listed_on, dates_of_birth, nationalities) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)",
            entry_rows,
        )
        await conn.executemany(
            "INSERT INTO app.sanctions_names (id, entry_id, import_id, name, tokens) "
            "VALUES ($1, $2, $3, $4, $5)",
            name_rows,
        )
        await conn.execute(
            "SELECT audit.append_event(NULL, 'system', NULL, 'sanctions.list_imported', "
            "'sanctions_list_import', $1, NULL, CAST($2 AS jsonb))",
            str(import_id),
            json.dumps(
                {
                    "operator": operator,
                    "source": source,
                    "file_sha256": digest,
                    "generated_on": parsed.generated_on.isoformat(),
                    "entries": len(entry_rows),
                    "names": len(name_rows),
                    "skipped": parsed.skipped,
                    "superseded": None if active is None else str(active["id"]),
                    "pack": pack.reference,
                },
                sort_keys=True,
            ),
        )
    return ImportResult(
        import_id,
        source,
        digest,
        parsed.generated_on.isoformat(),
        len(entry_rows),
        len(name_rows),
        len(parsed.skipped),
        unchanged=False,
    )


async def _main(source: str, path: Path, operator: str) -> int:
    settings = Settings()
    if settings.db_migrator_password is None:
        print("AZINCO_DB_MIGRATOR_PASSWORD is required to import a list.", file=sys.stderr)
        return 2
    conn = await asyncpg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
        user=settings.db_migrator_user,
        password=settings.db_migrator_password.get_secret_value(),
    )
    try:
        result = await import_list(
            conn, load_screening_pack(), source, path.read_bytes(), path.name, operator
        )
    except ImportRefusedError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    finally:
        await conn.close()
    state = "ALREADY ACTIVE (nothing changed)" if result.unchanged else "IMPORTED"
    print(
        f"{state}: {result.source} generated {result.generated_on}, "
        f"{result.entries} entries, {result.names} names, {result.skipped} without a name, "
        f"sha256 {result.file_sha256}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import an official sanctions list file.")
    parser.add_argument("--source", required=True, choices=["un_consolidated", "uk_sanctions_list"])
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--operator", required=True, help="name of the person importing")
    args = parser.parse_args(argv)
    if not args.file.is_file():
        print(f"File not found: {args.file}", file=sys.stderr)
        return 2
    return asyncio.run(_main(args.source, args.file, args.operator))


if __name__ == "__main__":
    raise SystemExit(main())
