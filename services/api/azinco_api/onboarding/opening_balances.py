"""Opening balances from the client's trial balance (Phase 1 Step 1.7; BS §6.2, §6.4, §6.9, §8.7).

Flow: the client uploads the opening trial balance (CSV) -> it is mapped through the stored client
mapping to the entity's ledger accounts and checked by the shared deterministic rules
(`azinco_common.opening_balances`) -> the upload is kept as evidence -> the Ledger Service creates a
**draft** opening journal whose every line points at that upload. The draft waits for the Reviewer
of Record; nothing here posts to the ledger, and no figure comes from an AI model.

A newer upload replaces an earlier draft (the old draft is discarded in the ledger, never deleted).
Once an opening journal is posted, uploads are refused: corrections go through reversal.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    require_principal,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.db.tenancy import tenant_session
from azinco_api.ledger.client import (
    LedgerClient,
    LedgerRejectedError,
    LedgerUnavailableError,
)
from azinco_api.onboarding.coa import CoaOnboardingError, load_master_template
from azinco_api.onboarding.router import _entity, _require, get_ledger_client
from azinco_common.coa import CoaTemplateError
from azinco_common.opening_balances import (
    OpeningBalanceError,
    build_opening_plan,
    opening_description,
    parse_trial_balance_csv,
)

router = APIRouter(
    prefix="/api/v1/onboarding", tags=["onboarding"], dependencies=[Depends(csrf_protect)]
)

EARLIEST_OPENING_DATE = date(1990, 1, 1)


class OpeningBalancesUpload(BaseModel):
    tenant_id: uuid.UUID
    opening_date: date
    file_name: str = Field(default="opening-trial-balance.csv", min_length=1, max_length=200)
    csv_content: str = Field(min_length=1, max_length=1_000_000)


_QUANTUM = Decimal("0.0001")


def _money(value: Any) -> str:
    """Exact amount as text with the ledger's 4 decimal places (never a float)."""
    return format(Decimal(value).quantize(_QUANTUM), "f")


async def _accounts(s: AsyncSession, entity_id: uuid.UUID) -> dict[str, uuid.UUID]:
    rows = (
        await s.execute(
            text("SELECT code, id FROM ledger.accounts WHERE entity_id = :eid AND active"),
            {"eid": entity_id},
        )
    ).all()
    return {str(code): account_id for code, account_id in rows}


async def _set_status(
    factory: async_sessionmaker[AsyncSession],
    principal: Principal,
    tenant_id: uuid.UUID,
    upload_id: uuid.UUID,
    status: str,
    journal_id: uuid.UUID | None = None,
) -> None:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        await s.execute(
            text(
                "UPDATE app.opening_balance_uploads SET status = :st, "
                "journal_id = COALESCE(:jid, journal_id) WHERE id = :id"
            ),
            {"st": status, "jid": journal_id, "id": upload_id},
        )


@router.post("/opening-balances", status_code=201)
async def upload_opening_balances(
    payload: OpeningBalancesUpload,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    ledger: Annotated[LedgerClient, Depends(get_ledger_client)],
) -> dict[str, Any]:
    """Check the opening trial balance and create the draft opening journal for review.

    Every problem in the file is returned at once (`errors`), so the client can fix them together.
    Debits must equal credits exactly; a difference is never posted to suspense.
    """
    _require(principal, payload.tenant_id, Permission.TENANT_MANAGE)
    today = datetime.now(UTC).date()
    if not EARLIEST_OPENING_DATE <= payload.opening_date <= today:
        raise ProblemHTTPException(
            422,
            f"The opening date must be between {EARLIEST_OPENING_DATE} and today.",
            "invalid_opening_date",
        )

    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        # One upload at a time per organisation, so two drafts cannot race each other.
        await s.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"opening-balances:{payload.tenant_id}"},
        )
        entity = await _entity(s, payload.tenant_id)
        if entity is None:
            raise ProblemHTTPException(
                409, "Set up the entity before uploading opening balances.", "entity_required"
            )
        posted = (
            await s.execute(
                text(
                    "SELECT 1 FROM ledger.journals WHERE entity_id = :eid AND source = 'opening' "
                    "AND status IN ('posted', 'reversed') LIMIT 1"
                ),
                {"eid": entity["id"]},
            )
        ).first()
        if posted is not None:
            raise ProblemHTTPException(
                409,
                "The opening journal is already posted. Corrections are made by the Reviewer of "
                "Record through a reversal, not by a new upload.",
                "opening_already_posted",
            )
        version = (
            await s.execute(
                text(
                    "SELECT template_version FROM app.tenant_coa_selections WHERE tenant_id = :tid"
                ),
                {"tid": payload.tenant_id},
            )
        ).scalar_one_or_none()
        mapping_rows = (
            await s.execute(
                text(
                    "SELECT client_gl_code, master_gl_code FROM app.client_coa_mappings "
                    "WHERE tenant_id = :tid"
                ),
                {"tid": payload.tenant_id},
            )
        ).all()
        if version is None or not mapping_rows:
            raise ProblemHTTPException(
                409,
                "Upload the client account mapping before the opening balances.",
                "client_mapping_required",
            )
        try:
            template = load_master_template(str(version))
            tb_lines = parse_trial_balance_csv(payload.csv_content)
            plan = build_opening_plan(
                lines=tb_lines,
                mapping={str(c): str(m) for c, m in mapping_rows},
                template=template,
                account_ids=await _accounts(s, entity["id"]),
            )
        except OpeningBalanceError as exc:
            raise ProblemHTTPException(
                422,
                f"The trial balance has {len(exc.problems)} problem(s); nothing was saved.",
                "invalid_trial_balance",
                errors=[{"message": p} for p in exc.problems],
            ) from exc
        except (CoaOnboardingError, CoaTemplateError) as exc:
            raise ProblemHTTPException(422, str(exc), "invalid_coa_selection") from exc

        currency = str(entity["functional_currency"])
        upload_id: uuid.UUID = (
            await s.execute(
                text(
                    """
                    INSERT INTO app.opening_balance_uploads (
                        tenant_id, entity_id, opening_date, file_name, content_sha256, content,
                        line_count, total_debit, total_credit, currency, template_version,
                        warnings, created_by
                    ) VALUES (
                        :tid, :eid, :od, :fn, :sha, :content, :n, :dr, :cr, :cur, :ver,
                        CAST(:warn AS jsonb), :uid
                    ) RETURNING id
                    """
                ),
                {
                    "tid": payload.tenant_id,
                    "eid": entity["id"],
                    "od": payload.opening_date,
                    "fn": payload.file_name.strip(),
                    "sha": hashlib.sha256(payload.csv_content.encode("utf-8")).hexdigest(),
                    "content": payload.csv_content,
                    "n": len(plan.lines),
                    "dr": plan.total_debit,
                    "cr": plan.total_credit,
                    "cur": currency,
                    "ver": template.version,
                    "warn": json.dumps(list(plan.warnings)),
                    "uid": principal.user_id,
                },
            )
        ).scalar_one()
        earlier = [
            (row_id, journal_id)
            for row_id, journal_id in (
                await s.execute(
                    text(
                        "SELECT id, journal_id FROM app.opening_balance_uploads "
                        "WHERE tenant_id = :tid AND status = 'draft_created' AND id <> :id"
                    ),
                    {"tid": payload.tenant_id, "id": upload_id},
                )
            ).all()
        ]
        await record(
            s,
            "opening_balances.uploaded",
            actor_id=principal.user_id,
            tenant_id=payload.tenant_id,
            resource_type="opening_balance_upload",
            resource_id=upload_id,
            details={
                "lines": len(plan.lines),
                "total": _money(plan.total_debit),
                "currency": currency,
                "warnings": len(plan.warnings),
            },
        )

    # The upload is committed, so it exists as evidence before the ledger references it.
    draft: dict[str, object] = {
        "entity_id": str(entity["id"]),
        "journal_date": payload.opening_date.isoformat(),
        "description": opening_description(payload.opening_date.isoformat(), template.version),
        "source": "opening",
        "lines": [
            {
                "account_id": str(line.account_id),
                "debit": _money(line.debit),
                "credit": _money(line.credit),
                "currency": currency,
                "evidence_type": "opening",
                "document_id": str(upload_id),
                "memo": line.memo,
            }
            for line in plan.lines
        ],
    }
    try:
        journal = await ledger.create_draft(
            tenant_id=payload.tenant_id, actor_id=principal.user_id, draft=draft
        )
    except (LedgerUnavailableError, LedgerRejectedError) as exc:
        await _set_status(factory, principal, payload.tenant_id, upload_id, "ledger_failed")
        if isinstance(exc, LedgerRejectedError):
            raise ProblemHTTPException(422, str(exc), exc.code) from exc
        raise ProblemHTTPException(
            503,
            "The ledger service is not available, so the draft journal was not created. "
            "Upload the trial balance again later.",
            "ledger_unavailable",
        ) from exc
    journal_id = uuid.UUID(str(journal["id"]))
    await _set_status(factory, principal, payload.tenant_id, upload_id, "draft_created", journal_id)

    # Replace earlier drafts. A discard that fails leaves that draft listed for the next upload.
    replaced: list[str] = []
    for old_upload, old_journal in earlier:
        if old_journal is not None:
            try:
                await ledger.discard_journal(
                    tenant_id=payload.tenant_id,
                    actor_id=principal.user_id,
                    journal_id=old_journal,
                    reason=f"Superseded by opening balance upload {upload_id}",
                )
            except (LedgerUnavailableError, LedgerRejectedError):
                continue
        await _set_status(factory, principal, payload.tenant_id, old_upload, "superseded")
        replaced.append(str(old_upload))

    async with tenant_session(factory, payload.tenant_id, principal.user_id) as s:
        await record(
            s,
            "opening_balances.draft_created",
            actor_id=principal.user_id,
            tenant_id=payload.tenant_id,
            resource_type="journal",
            resource_id=journal_id,
            details={"upload_id": str(upload_id), "superseded_uploads": replaced},
        )
    return {
        "upload_id": str(upload_id),
        "journal_id": str(journal_id),
        "journal_status": str(journal.get("status", "draft")),
        "opening_date": payload.opening_date.isoformat(),
        "currency": currency,
        "total_debit": _money(plan.total_debit),
        "total_credit": _money(plan.total_credit),
        "line_count": len(plan.lines),
        "warnings": list(plan.warnings),
        "skipped_zero_lines": list(plan.skipped_zero_lines),
        "superseded_uploads": replaced,
        "next_step": "The draft opening journal is waiting for the Reviewer of Record.",
    }


@router.get("/opening-balances")
async def get_opening_balances(
    tenant_id: uuid.UUID,
    principal: Annotated[Principal, Depends(require_principal)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> dict[str, Any]:
    """The latest upload, its checks, and the opening journal's status and lines (read-only)."""
    _require(principal, tenant_id, Permission.TENANT_READ)
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        upload = (
            (
                await s.execute(
                    text(
                        "SELECT id, opening_date, file_name, content_sha256, line_count, "
                        "total_debit, total_credit, currency, template_version, warnings, "
                        "journal_id, status, created_at FROM app.opening_balance_uploads "
                        "WHERE tenant_id = :tid ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"tid": tenant_id},
                )
            )
            .mappings()
            .first()
        )
        if upload is None:
            return {"upload": None, "journal": None}
        journal: dict[str, Any] | None = None
        if upload["journal_id"] is not None:
            head = (
                (
                    await s.execute(
                        text(
                            "SELECT id, status::text AS status, journal_date FROM ledger.journals "
                            "WHERE id = :jid"
                        ),
                        {"jid": upload["journal_id"]},
                    )
                )
                .mappings()
                .first()
            )
            lines = (
                (
                    await s.execute(
                        text(
                            "SELECT l.line_no, a.code, a.name, l.debit, l.credit, l.memo "
                            "FROM ledger.journal_lines l JOIN ledger.accounts a "
                            "ON a.id = l.account_id WHERE l.journal_id = :jid ORDER BY l.line_no"
                        ),
                        {"jid": upload["journal_id"]},
                    )
                )
                .mappings()
                .all()
            )
            if head is not None:
                journal = {
                    "id": str(head["id"]),
                    "status": head["status"],
                    "journal_date": head["journal_date"].isoformat(),
                    "lines": [
                        {
                            "line_no": r["line_no"],
                            "account_code": r["code"],
                            "account_name": r["name"],
                            "debit": _money(r["debit"]),
                            "credit": _money(r["credit"]),
                            "memo": r["memo"],
                        }
                        for r in lines
                    ],
                }
    return {
        "upload": {
            "id": str(upload["id"]),
            "opening_date": upload["opening_date"].isoformat(),
            "file_name": upload["file_name"],
            "content_sha256": upload["content_sha256"],
            "line_count": upload["line_count"],
            "total_debit": _money(upload["total_debit"]),
            "total_credit": _money(upload["total_credit"]),
            "currency": str(upload["currency"]),
            "template_version": upload["template_version"],
            "warnings": list(upload["warnings"]),
            "status": upload["status"],
            "created_at": upload["created_at"].isoformat(),
        },
        "journal": journal,
    }
