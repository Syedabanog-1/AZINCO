"""Sanctions screening API (Phase 1 Step 1.3d, migration 0017, ADR-0023).

Reviewer-only (`kyc:verify`, verified MFA session). Screening results are never shown to the
client: telling a client that it, or someone behind it, may be on a sanctions list could amount
to tipping off.

* `GET  /api/v1/tenants/{tenant_id}/sanctions`: the lists in use, the current screening and its
  results, whether it is out of date, and whether the settings rest on approved policy.
* `POST .../sanctions/screenings`: screen the client's name and every current party against the
  ACTIVE imports of every source in the screening pack. The previous run is superseded.
* `POST .../sanctions/results/{result_id}/decision`: resolve a possible match as
  `false_positive` or `confirmed_match`, with the reason.

Matching is deterministic code (`azinco_api.sanctions.screening`). The platform flags; a reviewer
decides. Every run and decision is audited.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.db.tenancy import tenant_session
from azinco_api.policy.gate import active_policy
from azinco_api.sanctions.screening import (
    NORMALISER_VERSION,
    ScreeningPack,
    ScreeningPackError,
    best_candidates,
    load_screening_pack,
    normalise,
)

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/sanctions",
    tags=["sanctions"],
    dependencies=[Depends(csrf_protect)],
)

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Reviewer = Annotated[Principal, Depends(require_tenant_permission(Permission.KYC_VERIFY))]

PACK_VERSION = "v1"
GUARD_SQLSTATES = frozenset({"23514", "23505", "23503", "42501"})


class DecisionIn(BaseModel):
    decision: Literal["false_positive", "confirmed_match"]
    note: str = Field(min_length=10, max_length=2000)


def _raise_refused(exc: DBAPIError) -> NoReturn:
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate not in GUARD_SQLSTATES:
        raise exc
    detail = str(exc.orig).splitlines()[-1][-200:]
    status = 403 if sqlstate == "42501" else 409
    raise ProblemHTTPException(
        status, f"The change was refused: {detail}", "sanctions_rule_refused"
    ) from exc


def _pack() -> ScreeningPack:
    try:
        return load_screening_pack(PACK_VERSION)
    except ScreeningPackError as exc:
        raise ProblemHTTPException(503, str(exc), "sanctions_pack_unavailable") from exc


async def sanctions_production_basis(session: AsyncSession, pack: ScreeningPack) -> dict[str, Any]:
    """True only when SAN-01 is ACTIVE, names this pack and lists exactly its sources."""
    san01 = await active_policy(session, "SAN-01")
    content = san01.content if san01 else {}
    listed = content.get("sources")
    matches = (
        san01 is not None
        and content.get("screening_pack") == pack.reference
        and isinstance(listed, list)
        and sorted(listed) == sorted(s.code for s in pack.sources)
    )
    return {
        "production_ready": bool(matches),
        "pack": {**pack.reference, "status": pack.status, "gaps": list(pack.gaps)},
        "policies": [
            {
                "policy": "SAN-01",
                "active": san01 is not None,
                "matches": bool(matches),
                "expects": "screening_pack naming this pack, and the same sources",
            }
        ],
    }


async def _active_imports(s: AsyncSession, pack: ScreeningPack) -> list[dict[str, Any]]:
    rows = (
        (
            await s.execute(
                text(
                    "SELECT id, source, file_sha256, generated_on, imported_at, entry_count, "
                    "name_count, normaliser_version FROM app.sanctions_list_imports "
                    "WHERE status = 'active' ORDER BY source"
                )
            )
        )
        .mappings()
        .all()
    )
    wanted = {src.code for src in pack.sources}
    oldest_ok = datetime.now(UTC) - timedelta(days=pack.max_import_age_days)
    return [
        {
            "import_id": str(r["id"]),
            "source": r["source"],
            "file_sha256": r["file_sha256"],
            "generated_on": r["generated_on"].isoformat(),
            "imported_at": r["imported_at"].isoformat(),
            "entries": r["entry_count"],
            "names": r["name_count"],
            "out_of_date": r["imported_at"] < oldest_ok,
            "normaliser_ok": r["normaliser_version"] == NORMALISER_VERSION,
        }
        for r in rows
        if r["source"] in wanted
    ]


def _result_out(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "subject_kind": row["subject_kind"],
        "party_id": None if row["party_id"] is None else str(row["party_id"]),
        "subject_name": row["subject_name"],
        "outcome": row["outcome"],
        "status": row["status"],
        "candidates": row["candidates"],
        "decided_by": None if row["decided_by"] is None else str(row["decided_by"]),
        "decided_at": None if row["decided_at"] is None else row["decided_at"].isoformat(),
        "decision_note": row["decision_note"],
    }


async def _state(s: AsyncSession, pack: ScreeningPack) -> dict[str, Any]:
    imports = await _active_imports(s, pack)
    run = (
        (
            await s.execute(
                text(
                    "SELECT id, pack_sha256, imports, subjects, possible_matches, "
                    "list_age_warning, production_ready, screened_by, screened_at "
                    "FROM app.sanctions_screening_runs WHERE status = 'current'"
                )
            )
        )
        .mappings()
        .first()
    )
    out: dict[str, Any] = {
        "lists": imports,
        "missing_sources": sorted(
            {src.code for src in pack.sources} - {i["source"] for i in imports}
        ),
        "policy_basis": await sanctions_production_basis(s, pack),
        "run": None,
    }
    if run is None:
        return out
    results = (
        (
            await s.execute(
                text(
                    "SELECT id, subject_kind, party_id, subject_name, outcome, status, "
                    "candidates, decided_by, decided_at, decision_note "
                    "FROM app.sanctions_screening_results WHERE run_id = :r "
                    "ORDER BY subject_kind, subject_name, id"
                ),
                {"r": run["id"]},
            )
        )
        .mappings()
        .all()
    )
    parties_changed = bool(
        await s.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM app.kyc_parties WHERE created_at > :t "
                "OR updated_at > :t OR removed_at > :t)"
            ),
            {"t": run["screened_at"]},
        )
    )
    used = {i["import_id"] for i in run["imports"]}
    lists_changed = used != {i["import_id"] for i in imports}
    out["run"] = {
        "id": str(run["id"]),
        "screened_by": str(run["screened_by"]),
        "screened_at": run["screened_at"].isoformat(),
        "pack_sha256": run["pack_sha256"],
        "imports": run["imports"],
        "subjects": run["subjects"],
        "possible_matches": run["possible_matches"],
        "open_matches": sum(1 for r in results if r["status"] == "open"),
        "confirmed_matches": sum(1 for r in results if r["status"] == "confirmed_match"),
        "list_age_warning": run["list_age_warning"],
        "production_ready_at_screening": run["production_ready"],
        # Rescreen when parties change or newer lists are imported (SAN-01 rescreen_on_change).
        "rescreen_needed": parties_changed or lists_changed or run["pack_sha256"] != pack.sha256,
        "results": [_result_out(r) for r in results],
    }
    return out


@router.get("")
async def get_sanctions(
    tenant_id: uuid.UUID, principal: Reviewer, factory: Factory
) -> dict[str, Any]:
    pack = _pack()
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return await _state(s, pack)


@router.post("/screenings", status_code=201)
async def run_screening(
    tenant_id: uuid.UUID, principal: Reviewer, factory: Factory
) -> dict[str, Any]:
    pack = _pack()
    ignore = frozenset(pack.ignore_tokens)
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            imports = await _active_imports(s, pack)
            missing = sorted({src.code for src in pack.sources} - {i["source"] for i in imports})
            if missing:
                raise ProblemHTTPException(
                    409,
                    f"Import the sanctions list(s) first: {', '.join(missing)}.",
                    "sanctions_lists_missing",
                )
            if not all(i["normaliser_ok"] for i in imports):
                raise ProblemHTTPException(
                    409,
                    "A list was imported with an older name normaliser; import it again.",
                    "sanctions_lists_reimport",
                )
            client_name = await s.scalar(text("SELECT name FROM app.tenants"))
            subjects: list[tuple[str, uuid.UUID | None, str, tuple[str, ...]]] = [
                ("client", None, str(client_name), ("individual", "entity"))
            ]
            for p in (
                await s.execute(
                    text(
                        "SELECT id, full_name, party_kind FROM app.kyc_parties "
                        "WHERE removed_at IS NULL ORDER BY created_at, id"
                    )
                )
            ).mappings():
                kinds = ("individual",) if p["party_kind"] == "person" else ("entity",)
                subjects.append(("party", p["id"], p["full_name"], kinds))

            unscreenable = [name for _, _, name, _ in subjects if not normalise(name, ignore)]
            if unscreenable:
                raise ProblemHTTPException(
                    422,
                    "These names have no Latin letters or digits to screen; record them in "
                    "Latin script.",
                    "sanctions_name_unscreenable",
                    errors=[{"message": n} for n in unscreenable],
                )

            import_ids = [uuid.UUID(i["import_id"]) for i in imports]
            outcomes = []
            for kind, party_id, name, entry_types in subjects:
                tokens = normalise(name, ignore)
                rows = (
                    (
                        await s.execute(
                            text(
                                "SELECT n.name, n.tokens, e.id AS entry_id, e.source, "
                                "e.external_ref, e.entry_type, e.primary_name, e.reference, "
                                "e.regime FROM app.sanctions_names n "
                                "JOIN app.sanctions_entries e ON e.id = n.entry_id "
                                "WHERE n.import_id = ANY(:imports) AND n.tokens && :tokens "
                                "AND e.entry_type = ANY(:types)"
                            ),
                            {"imports": import_ids, "tokens": tokens, "types": list(entry_types)},
                        )
                    )
                    .mappings()
                    .all()
                )
                found = best_candidates(tokens, [dict(r) for r in rows], pack)
                outcomes.append((kind, party_id, name, tokens, found))

            basis = await sanctions_production_basis(s, pack)
            await s.execute(
                text(
                    "UPDATE app.sanctions_screening_runs SET status = 'superseded' "
                    "WHERE status = 'current'"
                )
            )
            possible = sum(1 for o in outcomes if o[4])
            run_id = await s.scalar(
                text(
                    "INSERT INTO app.sanctions_screening_runs (tenant_id, pack_id, pack_version, "
                    "pack_sha256, imports, subjects, possible_matches, list_age_warning, "
                    "production_ready) VALUES (:t, :pid, :pv, :ps, CAST(:imports AS jsonb), "
                    ":n, :pm, :old, :ready) RETURNING id"
                ),
                {
                    "t": tenant_id,
                    "pid": pack.pack_id,
                    "pv": pack.version,
                    "ps": pack.sha256,
                    "imports": json.dumps(
                        [
                            {
                                k: i[k]
                                for k in (
                                    "import_id",
                                    "source",
                                    "file_sha256",
                                    "generated_on",
                                    "imported_at",
                                )
                            }
                            for i in imports
                        ]
                    ),
                    "n": len(outcomes),
                    "pm": possible,
                    "old": any(i["out_of_date"] for i in imports),
                    "ready": basis["production_ready"],
                },
            )
            for kind, party_id, name, tokens, found in outcomes:
                await s.execute(
                    text(
                        "INSERT INTO app.sanctions_screening_results (tenant_id, run_id, "
                        "subject_kind, party_id, subject_name, subject_tokens, outcome, "
                        "candidates, status) VALUES (:t, :r, :k, :p, :n, :tok, :o, "
                        "CAST(:c AS jsonb), :st)"
                    ),
                    {
                        "t": tenant_id,
                        "r": run_id,
                        "k": kind,
                        "p": party_id,
                        "n": name,
                        "tok": tokens,
                        "o": "possible_match" if found else "no_match",
                        "c": json.dumps(
                            [
                                {
                                    "source": c.source,
                                    "external_ref": c.external_ref,
                                    "entry_type": c.entry_type,
                                    "matched_name": c.matched_name,
                                    "primary_name": c.primary_name,
                                    "reference": c.reference,
                                    "regime": c.regime,
                                    "score": str(c.score),
                                }
                                for c in found
                            ]
                        ),
                        "st": "open" if found else "no_match",
                    },
                )
            await record(
                s,
                "sanctions.screened",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="sanctions_screening_run",
                resource_id=run_id,
                details={
                    "subjects": len(outcomes),
                    "possible_matches": possible,
                    "imports": [i["file_sha256"] for i in imports],
                    "pack": pack.reference,
                },
            )
            return await _state(s, pack)
    except DBAPIError as exc:
        _raise_refused(exc)


@router.post("/results/{result_id}/decision")
async def decide_result(
    tenant_id: uuid.UUID,
    result_id: uuid.UUID,
    payload: DecisionIn,
    principal: Reviewer,
    factory: Factory,
) -> dict[str, Any]:
    note = " ".join(payload.note.split())
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            row = (
                (
                    await s.execute(
                        text(
                            "UPDATE app.sanctions_screening_results SET status = :st, "
                            "decision_note = :n WHERE id = :i RETURNING id, subject_kind, "
                            "party_id, subject_name, outcome, status, candidates, decided_by, "
                            "decided_at, decision_note"
                        ),
                        {"st": payload.decision, "n": note, "i": result_id},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ProblemHTTPException(404, "Result not found.", "not_found")
            await record(
                s,
                f"sanctions.{payload.decision}",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="sanctions_screening_result",
                resource_id=result_id,
                details={"decision": payload.decision},
            )
            return _result_out(row)
    except DBAPIError as exc:
        _raise_refused(exc)


async def screening_flags(s: AsyncSession) -> list[str]:
    """Risk escalations from the current screening (used by the risk assessment, Step 1.3c)."""
    rows = (
        await s.execute(
            text(
                "SELECT DISTINCT res.status FROM app.sanctions_screening_results res "
                "JOIN app.sanctions_screening_runs run ON run.id = res.run_id "
                "WHERE run.status = 'current' AND res.status IN ('open', 'confirmed_match')"
            )
        )
    ).scalars()
    found = set(rows)
    flags = []
    if "open" in found:
        flags.append("possible_sanctions_match")
    if "confirmed_match" in found:
        flags.append("confirmed_sanctions_prohibition")
    return flags
