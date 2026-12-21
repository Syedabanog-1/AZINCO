"""Tasks, completeness checklist, quotes and change requests (Phase 1 Step 1.5, ADR-0026).

Client and staff (`/api/v1/tenants/{tenant_id}/tasks`):

* `GET ""`, `GET /{id}` (`task:read`): tasks, and one task with its checklist, quotes, change
  requests, state history and the moves the caller may make.
* `POST ""`, `PUT /{id}` (`task:create`): a draft task under the engagement in force; its scope
  changes only while it is a draft (Base Standard §4.2 step 2).
* checklist: attach or detach a clean document, mark an optional item not applicable (§9.5).
* `POST /{id}/quotes/{q}/accept|decline` (`engagement:sign`, owners): accepting the task quote
  moves the task to Pending Advance, or Engagement Confirmed under pay on completion (§4.3).
* `POST /{id}/change-requests` and `/withdraw`: extra scope or client-caused rework (§9.4).
* `POST /{id}/transitions`: the other moves of §4.3, for the actor the transition table names.

Platform administrators (`/api/v1/platform/clients/{tenant_id}/tasks`, `platform:pricing_manage`):
list and read tasks, preview, issue and withdraw quotes (§9.2), and their own moves (archive,
close). Moves made by a payment are refused here and in the database until Step 1.6.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    require_mfa_satisfied,
    require_platform_permission,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission, tenant_permissions
from azinco_api.auth.service import Principal
from azinco_api.db.models import TenantRole
from azinco_api.db.tenancy import tenant_session
from azinco_api.engagement.letter import MODE_TITLES, PAYMENT_TITLES, SERVICES, Service
from azinco_api.tasks.checklist import ChecklistPackError, lines_for, load_pack
from azinco_api.tasks.pricing import PRICING_TITLES, QuoteIn, compute, quote_sha256
from azinco_api.tasks.states import (
    CHANGE_REQUEST_STATES,
    LABELS,
    PROCESSING_STATES,
    Transition,
    allowed_from,
    find,
)

tenant_router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/tasks",
    tags=["tasks"],
    dependencies=[Depends(csrf_protect)],
)
admin_router = APIRouter(
    prefix="/api/v1/platform/clients/{tenant_id}/tasks",
    tags=["tasks"],
    dependencies=[Depends(csrf_protect)],
)

Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
Reader = Annotated[Principal, Depends(require_tenant_permission(Permission.TASK_READ))]
Maker = Annotated[Principal, Depends(require_tenant_permission(Permission.TASK_CREATE))]
Uploader = Annotated[Principal, Depends(require_tenant_permission(Permission.DOCUMENT_UPLOAD))]
Signer = Annotated[Principal, Depends(require_tenant_permission(Permission.ENGAGEMENT_SIGN))]
SignedIn = Annotated[Principal, Depends(require_mfa_satisfied)]
Admin = Annotated[
    Principal, Depends(require_platform_permission(Permission.PLATFORM_PRICING_MANAGE))
]

GUARD_SQLSTATES = frozenset({"23514", "23505", "23503", "42501"})
CHECKLIST_VERSION = "v1"
STAFF_ROLES = {TenantRole.REVIEWER, TenantRole.SECOND_REVIEWER, TenantRole.SUPPORT_OPS}
REVIEWER_ROLES = {TenantRole.REVIEWER, TenantRole.SECOND_REVIEWER}
PAYMENT_NOTE = (
    "Recorded only when the payment arrives through Banking Channels or a card gateway "
    "(Step 1.6). Until then no work starts before the advance and no deliverable is released "
    "before the balance (Base Standard 5.1)."
)
ESCROW_DISCLOSURE = (
    "Advance received and committed to your task. Funds are held in AZINCO's operating account, "
    "not a segregated escrow account."
)


def _raise_refused(exc: DBAPIError) -> NoReturn:
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate not in GUARD_SQLSTATES:
        raise exc
    detail = str(exc.orig).splitlines()[-1][-240:]
    status = 403 if sqlstate == "42501" else 409
    raise ProblemHTTPException(
        status, f"The change was refused: {detail}", "task_rule_refused"
    ) from exc


# ----------------------------------------------------------------------------- inputs
class TaskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=200)
    services: list[Service] = Field(min_length=1, max_length=len(SERVICES))
    period_start: date
    period_end: date
    deadline: date | None = None
    priority: Literal["normal", "rush"] = "normal"

    @model_validator(mode="after")
    def _valid(self) -> TaskIn:
        if len(set(self.services)) != len(self.services):
            raise ValueError("each service once")
        self.services = [s for s in SERVICES if s in self.services]
        if self.period_end < self.period_start:
            raise ValueError("the period ends before it starts")
        if self.deadline is not None and self.deadline < datetime.now(UTC).date():
            raise ValueError("the deadline is in the past")
        return self


class AttachIn(BaseModel):
    document_id: uuid.UUID


class ItemStatusIn(BaseModel):
    status: Literal["needed", "not_applicable"]
    note: str | None = Field(default=None, max_length=1000)


class AcceptQuoteIn(BaseModel):
    quote_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DeclineIn(BaseModel):
    reason: str = Field(min_length=5, max_length=2000)


class ChangeRequestIn(BaseModel):
    kind: Literal["extra_scope", "client_rework"]
    description: str = Field(min_length=10, max_length=2000)


class MoveIn(BaseModel):
    to_state: str = Field(max_length=40)
    reason: str | None = Field(default=None, max_length=2000)


# ----------------------------------------------------------------------------- reads
TASK_COLUMNS = (
    "t.id, t.engagement_id, t.title, t.services, t.period_start, t.period_end, t.deadline, "
    "t.priority, t.payment_model, t.state, t.state_reason, t.state_changed_at, t.scope_version, "
    "t.checklist_pack_id, t.checklist_version, t.checklist_sha256, t.clock_paused_at, "
    "t.response_due_at, t.paused_seconds, t.approved_by_name, t.approved_at, t.created_at"
)


def _task_out(r: Any) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "engagement_id": str(r["engagement_id"]),
        "title": r["title"],
        "services": list(r["services"]),
        "period_start": r["period_start"].isoformat(),
        "period_end": r["period_end"].isoformat(),
        "deadline": None if r["deadline"] is None else r["deadline"].isoformat(),
        "priority": r["priority"],
        "payment_model": r["payment_model"],
        "payment_model_title": PAYMENT_TITLES[r["payment_model"]],
        "state": r["state"],
        "state_label": LABELS[r["state"]],
        "state_reason": r["state_reason"],
        "state_changed_at": r["state_changed_at"].isoformat(),
        "scope_version": r["scope_version"],
        "processing_allowed": r["state"] in PROCESSING_STATES,
        "clock": {
            "paused": r["clock_paused_at"] is not None,
            "paused_at": None if r["clock_paused_at"] is None else r["clock_paused_at"].isoformat(),
            "response_due_at": None
            if r["response_due_at"] is None
            else r["response_due_at"].isoformat(),
            "paused_seconds": r["paused_seconds"],
        },
        "approved_by_name": r["approved_by_name"],
        "approved_at": None if r["approved_at"] is None else r["approved_at"].isoformat(),
        "created_at": r["created_at"].isoformat(),
    }


def _quote_out(r: Any) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "version": r["version"],
        "change_request_id": None
        if r["change_request_id"] is None
        else str(r["change_request_id"]),
        "status": r["status"],
        "pricing_model": r["pricing_model"],
        "pricing_model_title": PRICING_TITLES[r["pricing_model"]],
        "lines": r["lines"],
        "factors": r["factors"],
        "includes": r["includes"],
        "requote_triggers": r["requote_triggers"],
        "currency": r["currency"],
        "subtotal": f"{r['subtotal']:.2f}",
        "advance_percent": None if r["advance_percent"] is None else f"{r['advance_percent']:.2f}",
        "advance_amount": None if r["advance_amount"] is None else f"{r['advance_amount']:.2f}",
        "valid_until": r["valid_until"].isoformat(),
        "expired": r["valid_until"] < datetime.now(UTC).date(),
        "scope_version": r["scope_version"],
        "quote_sha256": r["quote_sha256"],
        "issued_by_name": r["issued_by_name"],
        "issued_at": r["issued_at"].isoformat(),
        "decided_by_name": r["decided_by_name"],
        "decided_at": None if r["decided_at"] is None else r["decided_at"].isoformat(),
        "decline_reason": r["decline_reason"],
    }


async def _task_row(s: AsyncSession, task_id: uuid.UUID) -> Any:
    row = (
        (
            await s.execute(
                text(f"SELECT {TASK_COLUMNS} FROM app.tasks t WHERE t.id = :i"),  # noqa: S608
                {"i": task_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    return row


async def _engagement_in_force(s: AsyncSession) -> Any:
    return (
        (
            await s.execute(
                text(
                    "SELECT id, services, period_start, period_end, delivery_mode, payment_model, "
                    "funds_handling, fee_currency, terms FROM app.engagements "
                    "WHERE status = 'accepted'"
                )
            )
        )
        .mappings()
        .first()
    )


def _actors(principal: Principal, tenant_id: uuid.UUID, admin: bool) -> set[str]:
    roles = set(principal.roles_in(tenant_id))
    actors: set[str] = set()
    if TenantRole.CLIENT_OWNER in roles or admin:
        actors.add("client_owner")
    if roles & STAFF_ROLES:
        actors.add("staff")
    if roles & REVIEWER_ROLES:
        actors.add("reviewer_licensed")
    if admin:
        actors.add("platform_admin")
    return actors


def _move_out(t: Transition) -> dict[str, Any]:
    return {
        "to_state": t.target,
        "to_label": LABELS[t.target],
        "label": t.label,
        "actor": t.actor,
        "reason_required": t.reason_required,
    }


async def _detail(
    s: AsyncSession, task_id: uuid.UUID, actors: set[str], *, staff_view: bool
) -> dict[str, Any]:
    from azinco_api.payments.router import invoices_for

    r = await _task_row(s, task_id)
    task = _task_out(r)
    eng = (
        (
            await s.execute(
                text(
                    "SELECT id, delivery_mode, payment_model, funds_handling, fee_currency, "
                    "period_start, period_end, services, terms, status FROM app.engagements "
                    "WHERE id = :e"
                ),
                {"e": r["engagement_id"]},
            )
        )
        .mappings()
        .one()
    )
    items = (
        (
            await s.execute(
                text(
                    "SELECT id, code, title, hint, required, services, status, note "
                    "FROM app.task_checklist_items WHERE task_id = :t ORDER BY required DESC, "
                    "code"
                ),
                {"t": task_id},
            )
        )
        .mappings()
        .all()
    )
    docs = (
        (
            await s.execute(
                text(
                    "SELECT td.item_id, td.document_id, td.attached_at, d.file_name "
                    "FROM app.task_documents td JOIN app.documents d ON d.id = td.document_id "
                    "WHERE td.task_id = :t ORDER BY td.attached_at"
                ),
                {"t": task_id},
            )
        )
        .mappings()
        .all()
    )
    by_item: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        by_item.setdefault(str(d["item_id"]), []).append(
            {
                "document_id": str(d["document_id"]),
                "file_name": d["file_name"],
                "attached_at": d["attached_at"].isoformat(),
            }
        )
    quotes = (
        (
            await s.execute(
                text(
                    "SELECT * FROM app.quotes WHERE task_id = :t AND (status <> 'superseded' "
                    "OR :staff) ORDER BY version DESC"
                ),
                {"t": task_id, "staff": staff_view},
            )
        )
        .mappings()
        .all()
    )
    crs = (
        (
            await s.execute(
                text(
                    "SELECT id, kind, description, status, quote_id, raised_at, decided_at "
                    "FROM app.change_requests WHERE task_id = :t ORDER BY raised_at DESC"
                ),
                {"t": task_id},
            )
        )
        .mappings()
        .all()
    )
    history = (
        (
            await s.execute(
                text(
                    "SELECT h.from_state, h.to_state, h.reason, h.changed_at, u.display_name "
                    "FROM app.task_state_history h LEFT JOIN app.users u ON u.id = h.actor_id "
                    "WHERE h.task_id = :t ORDER BY h.changed_at, h.id"
                ),
                {"t": task_id},
            )
        )
        .mappings()
        .all()
    )
    pack = load_pack(CHECKLIST_VERSION)
    moves = allowed_from(r["state"], r["payment_model"])
    item_list = [
        {
            "id": str(i["id"]),
            "code": i["code"],
            "title": i["title"],
            "hint": i["hint"],
            "required": i["required"],
            "services": list(i["services"]),
            "status": i["status"],
            "note": i["note"],
            "documents": by_item.get(str(i["id"]), []),
        }
        for i in items
    ]
    missing = [i for i in item_list if i["required"] and i["status"] != "provided"]
    return {
        "task": task,
        "engagement": {
            "id": str(eng["id"]),
            "status": eng["status"],
            "delivery_mode": eng["delivery_mode"],
            "delivery_mode_title": MODE_TITLES[eng["delivery_mode"]],
            "payment_model": eng["payment_model"],
            "payment_model_title": PAYMENT_TITLES[eng["payment_model"]],
            "funds_handling": eng["funds_handling"],
            "fee_currency": eng["fee_currency"],
            "period_start": eng["period_start"].isoformat(),
            "period_end": eng["period_end"].isoformat(),
            "services": list(eng["services"]),
            "advance_percent": eng["terms"].get("advance_percent"),
            "response_period_days": eng["terms"].get("response_period_days"),
        },
        "escrow_disclosure": ESCROW_DISCLOSURE if eng["funds_handling"] == "ledger" else None,
        "checklist": {
            "pack": {
                "id": r["checklist_pack_id"],
                "version": r["checklist_version"],
                "sha256": r["checklist_sha256"],
                "status": pack.status if pack.sha256 == r["checklist_sha256"] else "unknown",
            },
            "items": item_list,
            "required_missing": len(missing),
            "complete": not missing,
        },
        "quotes": [_quote_out(q) for q in quotes],
        "invoices": await invoices_for(s, task_id=task_id, staff=staff_view),
        "change_requests": [
            {
                "id": str(c["id"]),
                "kind": c["kind"],
                "description": c["description"],
                "status": c["status"],
                "quote_id": None if c["quote_id"] is None else str(c["quote_id"]),
                "raised_at": c["raised_at"].isoformat(),
                "decided_at": None if c["decided_at"] is None else c["decided_at"].isoformat(),
            }
            for c in crs
        ],
        "history": [
            {
                "from_state": h["from_state"],
                "to_state": h["to_state"],
                "to_label": LABELS[h["to_state"]],
                "reason": h["reason"],
                "by": h["display_name"],
                "at": h["changed_at"].isoformat(),
            }
            for h in history
        ],
        "moves": [_move_out(t) for t in moves if t.actor in actors],
        "waiting_for": [
            {**_move_out(t), "note": PAYMENT_NOTE if t.actor == "payment" else None}
            for t in moves
            if t.actor in ("payment", "quote")
        ],
        "can": {
            "edit_scope": r["state"] == "draft",
            "attach": r["state"]
            in {
                "draft",
                "pending_advance",
                "engagement_confirmed",
                "in_escrow",
                "awaiting_client_info",
            },
            "raise_change": r["state"] in CHANGE_REQUEST_STATES,
        },
    }


async def _list(s: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        (
            await s.execute(
                text(
                    f"SELECT {TASK_COLUMNS}, "  # noqa: S608
                    "(SELECT count(*) FROM app.task_checklist_items i WHERE i.task_id = t.id "
                    " AND i.required AND i.status <> 'provided') AS required_missing, "
                    "(SELECT q.subtotal FROM app.quotes q WHERE q.task_id = t.id "
                    " AND q.change_request_id IS NULL AND q.status IN ('issued', 'accepted') "
                    " ORDER BY q.version DESC LIMIT 1) AS quoted, "
                    "(SELECT q.status FROM app.quotes q WHERE q.task_id = t.id "
                    " AND q.change_request_id IS NULL AND q.status IN ('issued', 'accepted') "
                    " ORDER BY q.version DESC LIMIT 1) AS quote_status "
                    "FROM app.tasks t ORDER BY t.created_at DESC LIMIT 500"
                )
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            **_task_out(r),
            "required_missing": r["required_missing"],
            "quote": None
            if r["quote_status"] is None
            else {"status": r["quote_status"], "subtotal": f"{r['quoted']:.2f}"},
        }
        for r in rows
    ]


# ----------------------------------------------------------------------------- tenant routes
@tenant_router.get("")
async def list_tasks(tenant_id: uuid.UUID, principal: Reader, factory: Factory) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        eng = await _engagement_in_force(s)
        tasks = await _list(s)
    return {
        "engagement": None
        if eng is None
        else {
            "id": str(eng["id"]),
            "services": list(eng["services"]),
            "period_start": eng["period_start"].isoformat(),
            "period_end": eng["period_end"].isoformat(),
            "payment_model": eng["payment_model"],
            "payment_model_title": PAYMENT_TITLES[eng["payment_model"]],
            "delivery_mode_title": MODE_TITLES[eng["delivery_mode"]],
            "fee_currency": eng["fee_currency"],
        },
        "tasks": tasks,
    }


@tenant_router.post("", status_code=201)
async def create_task(
    tenant_id: uuid.UUID, payload: TaskIn, principal: Maker, factory: Factory
) -> dict[str, Any]:
    try:
        pack = load_pack(CHECKLIST_VERSION)
    except ChecklistPackError as exc:
        raise ProblemHTTPException(503, str(exc), "checklist_unavailable") from exc
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            eng = await _engagement_in_force(s)
            if eng is None:
                raise ProblemHTTPException(
                    409,
                    "Tasks are created under an engagement letter in force (Base Standard 9.1).",
                    "engagement_required",
                )
            problems = _scope_problems(payload, eng)
            if problems:
                raise ProblemHTTPException(
                    422,
                    "The task is outside the engagement.",
                    "task_outside_engagement",
                    errors=problems,
                )
            task_id = (
                await s.execute(
                    text(
                        "INSERT INTO app.tasks (tenant_id, engagement_id, title, services, "
                        "period_start, period_end, deadline, priority, checklist_pack_id, "
                        "checklist_version, checklist_sha256) VALUES (:t, :e, :ti, "
                        "CAST(:sv AS text[]), :ps, :pe, :dl, :pr, :pid, :pv, :ph) RETURNING id"
                    ),
                    {
                        "t": tenant_id,
                        "e": eng["id"],
                        "ti": " ".join(payload.title.split()),
                        "sv": payload.services,
                        "ps": payload.period_start,
                        "pe": payload.period_end,
                        "dl": payload.deadline,
                        "pr": payload.priority,
                        "pid": pack.pack_id,
                        "pv": pack.version,
                        "ph": pack.sha256,
                    },
                )
            ).scalar_one()
            for line in lines_for(pack, payload.services):
                await s.execute(
                    text(
                        "INSERT INTO app.task_checklist_items (tenant_id, task_id, code, title, "
                        "hint, required, services) VALUES (:t, :k, :c, :ti, :h, :r, "
                        "CAST(:sv AS text[]))"
                    ),
                    {
                        "t": tenant_id,
                        "k": task_id,
                        "c": line.code,
                        "ti": line.title,
                        "h": line.hint,
                        "r": line.required,
                        "sv": list(line.services),
                    },
                )
            await record(
                s,
                "task.created",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="task",
                resource_id=task_id,
                details={"services": payload.services, "checklist_sha256": pack.sha256},
            )
            actors = _actors(principal, tenant_id, admin=False)
            return await _detail(s, task_id, actors, staff_view=False)
    except DBAPIError as exc:
        _raise_refused(exc)


def _scope_problems(payload: TaskIn, eng: Any) -> list[dict[str, str]]:
    problems = []
    outside = [s for s in payload.services if s not in eng["services"]]
    if outside:
        problems.append(
            {"field": "services", "message": f"Not in the engagement: {', '.join(outside)}."}
        )
    if payload.period_start < eng["period_start"] or payload.period_end > eng["period_end"]:
        problems.append(
            {
                "field": "period",
                "message": f"The engagement covers {eng['period_start']} to {eng['period_end']}.",
            }
        )
    return problems


@tenant_router.get("/{task_id}")
async def get_task(
    tenant_id: uuid.UUID, task_id: uuid.UUID, principal: Reader, factory: Factory
) -> dict[str, Any]:
    roles = set(principal.roles_in(tenant_id))
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return await _detail(
            s,
            task_id,
            _actors(principal, tenant_id, admin=False),
            staff_view=bool(roles & STAFF_ROLES),
        )


@tenant_router.put("/{task_id}")
async def update_task(
    tenant_id: uuid.UUID, task_id: uuid.UUID, payload: TaskIn, principal: Maker, factory: Factory
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            r = await _task_row(s, task_id)
            if r["state"] != "draft":
                raise ProblemHTTPException(
                    409,
                    "The scope changes only while the task is a draft; raise a change request.",
                    "task_not_draft",
                )
            eng = await _engagement_in_force(s)
            if eng is None or eng["id"] != r["engagement_id"]:
                raise ProblemHTTPException(
                    409, "The engagement is not in force.", "engagement_required"
                )
            problems = _scope_problems(payload, eng)
            if problems:
                raise ProblemHTTPException(
                    422,
                    "The task is outside the engagement.",
                    "task_outside_engagement",
                    errors=problems,
                )
            if list(r["services"]) != payload.services:
                raise ProblemHTTPException(
                    409,
                    "The services fix the checklist; cancel this draft and create a new task.",
                    "services_fixed",
                )
            await s.execute(
                text(
                    "UPDATE app.tasks SET title = :ti, period_start = :ps, period_end = :pe, "
                    "deadline = :dl, priority = :pr WHERE id = :i"
                ),
                {
                    "ti": " ".join(payload.title.split()),
                    "ps": payload.period_start,
                    "pe": payload.period_end,
                    "dl": payload.deadline,
                    "pr": payload.priority,
                    "i": task_id,
                },
            )
            await record(
                s,
                "task.scope_changed",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="task",
                resource_id=task_id,
                details={"period": [str(payload.period_start), str(payload.period_end)]},
            )
            return await _detail(s, task_id, _actors(principal, tenant_id, False), staff_view=False)
    except DBAPIError as exc:
        _raise_refused(exc)


@tenant_router.post("/{task_id}/checklist/{item_id}/documents", status_code=201)
async def attach_document(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: AttachIn,
    principal: Uploader,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            await _task_row(s, task_id)
            await s.execute(
                text(
                    "INSERT INTO app.task_documents (tenant_id, task_id, item_id, document_id) "
                    "VALUES (:t, :k, :i, :d)"
                ),
                {"t": tenant_id, "k": task_id, "i": item_id, "d": payload.document_id},
            )
            await record(
                s,
                "task.document_attached",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="task",
                resource_id=task_id,
                details={"item_id": str(item_id), "document_id": str(payload.document_id)},
            )
            roles = set(principal.roles_in(tenant_id))
            return await _detail(
                s,
                task_id,
                _actors(principal, tenant_id, False),
                staff_view=bool(roles & STAFF_ROLES),
            )
    except DBAPIError as exc:
        _raise_refused(exc)


@tenant_router.delete("/{task_id}/checklist/{item_id}/documents/{document_id}")
async def detach_document(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    item_id: uuid.UUID,
    document_id: uuid.UUID,
    principal: Uploader,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            gone = (
                await s.execute(
                    text(
                        "DELETE FROM app.task_documents WHERE task_id = :k AND item_id = :i "
                        "AND document_id = :d RETURNING id"
                    ),
                    {"k": task_id, "i": item_id, "d": document_id},
                )
            ).first()
            if gone is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            await record(
                s,
                "task.document_detached",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="task",
                resource_id=task_id,
                details={"item_id": str(item_id), "document_id": str(document_id)},
            )
            roles = set(principal.roles_in(tenant_id))
            return await _detail(
                s,
                task_id,
                _actors(principal, tenant_id, False),
                staff_view=bool(roles & STAFF_ROLES),
            )
    except DBAPIError as exc:
        _raise_refused(exc)


@tenant_router.post("/{task_id}/checklist/{item_id}/status")
async def set_item_status(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: ItemStatusIn,
    principal: Uploader,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            done = (
                await s.execute(
                    text(
                        "UPDATE app.task_checklist_items SET status = :st, note = :n "
                        "WHERE id = :i AND task_id = :k RETURNING id"
                    ),
                    {
                        "st": payload.status,
                        "n": (payload.note or "").strip() or None,
                        "i": item_id,
                        "k": task_id,
                    },
                )
            ).first()
            if done is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            await record(
                s,
                "task.checklist_item_marked",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="task",
                resource_id=task_id,
                details={"item_id": str(item_id), "status": payload.status},
            )
            roles = set(principal.roles_in(tenant_id))
            return await _detail(
                s,
                task_id,
                _actors(principal, tenant_id, False),
                staff_view=bool(roles & STAFF_ROLES),
            )
    except DBAPIError as exc:
        _raise_refused(exc)


async def _decide_quote(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    quote_id: uuid.UUID,
    principal: Principal,
    factory: async_sessionmaker[AsyncSession],
    *,
    status: str,
    sha: str | None,
    reason: str | None,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            q = (
                (
                    await s.execute(
                        text(
                            "SELECT status, quote_sha256, valid_until, subtotal, currency, "
                            "change_request_id FROM app.quotes WHERE id = :q AND task_id = :k"
                        ),
                        {"q": quote_id, "k": task_id},
                    )
                )
                .mappings()
                .first()
            )
            if q is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            if q["status"] != "issued":
                raise ProblemHTTPException(409, "This quote is not open.", "quote_not_open")
            if sha is not None and q["quote_sha256"] != sha:
                raise ProblemHTTPException(
                    409, "The quote changed since you opened it; read it again.", "quote_changed"
                )
            if status == "accepted" and q["valid_until"] < datetime.now(UTC).date():
                raise ProblemHTTPException(409, "This quote has expired.", "quote_expired")
            await s.execute(
                text("UPDATE app.quotes SET status = :st, decline_reason = :r WHERE id = :q"),
                {"st": status, "r": reason, "q": quote_id},
            )
            await record(
                s,
                f"quote.{status}",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="quote",
                resource_id=quote_id,
                details={
                    "task_id": str(task_id),
                    "subtotal": f"{q['subtotal']:.2f}",
                    "currency": q["currency"],
                    "quote_sha256": q["quote_sha256"],
                    "change_request_id": None
                    if q["change_request_id"] is None
                    else str(q["change_request_id"]),
                },
            )
            return await _detail(s, task_id, _actors(principal, tenant_id, False), staff_view=False)
    except DBAPIError as exc:
        _raise_refused(exc)


@tenant_router.post("/{task_id}/quotes/{quote_id}/accept")
async def accept_quote(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    quote_id: uuid.UUID,
    payload: AcceptQuoteIn,
    principal: Signer,
    factory: Factory,
) -> dict[str, Any]:
    return await _decide_quote(
        tenant_id,
        task_id,
        quote_id,
        principal,
        factory,
        status="accepted",
        sha=payload.quote_sha256,
        reason=None,
    )


@tenant_router.post("/{task_id}/quotes/{quote_id}/decline")
async def decline_quote(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    quote_id: uuid.UUID,
    payload: DeclineIn,
    principal: Signer,
    factory: Factory,
) -> dict[str, Any]:
    return await _decide_quote(
        tenant_id,
        task_id,
        quote_id,
        principal,
        factory,
        status="declined",
        sha=None,
        reason=payload.reason.strip(),
    )


@tenant_router.post("/{task_id}/change-requests", status_code=201)
async def raise_change_request(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    payload: ChangeRequestIn,
    principal: SignedIn,
    factory: Factory,
) -> dict[str, Any]:
    perms = tenant_permissions(principal.roles_in(tenant_id))
    if Permission.TASK_CREATE not in perms and Permission.REVIEW_ITEM_DECIDE not in perms:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            r = await _task_row(s, task_id)
            if r["state"] not in CHANGE_REQUEST_STATES:
                raise ProblemHTTPException(
                    409,
                    "Change requests are for open tasks; while a draft, change the task itself.",
                    "task_not_open",
                )
            cr_id = (
                await s.execute(
                    text(
                        "INSERT INTO app.change_requests (tenant_id, task_id, kind, description) "
                        "VALUES (:t, :k, :kind, :d) RETURNING id"
                    ),
                    {
                        "t": tenant_id,
                        "k": task_id,
                        "kind": payload.kind,
                        "d": payload.description.strip(),
                    },
                )
            ).scalar_one()
            await record(
                s,
                "change_request.raised",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="change_request",
                resource_id=cr_id,
                details={"task_id": str(task_id), "kind": payload.kind},
            )
            roles = set(principal.roles_in(tenant_id))
            return await _detail(
                s,
                task_id,
                _actors(principal, tenant_id, False),
                staff_view=bool(roles & STAFF_ROLES),
            )
    except DBAPIError as exc:
        _raise_refused(exc)


@tenant_router.post("/{task_id}/change-requests/{cr_id}/withdraw")
async def withdraw_change_request(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    cr_id: uuid.UUID,
    principal: Reader,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            done = (
                await s.execute(
                    text(
                        "UPDATE app.change_requests SET status = 'withdrawn' "
                        "WHERE id = :c AND task_id = :k RETURNING id"
                    ),
                    {"c": cr_id, "k": task_id},
                )
            ).first()
            if done is None:
                raise ProblemHTTPException(404, "Not found.", "not_found")
            await record(
                s,
                "change_request.withdrawn",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="change_request",
                resource_id=cr_id,
                details={"task_id": str(task_id)},
            )
            roles = set(principal.roles_in(tenant_id))
            return await _detail(
                s,
                task_id,
                _actors(principal, tenant_id, False),
                staff_view=bool(roles & STAFF_ROLES),
            )
    except DBAPIError as exc:
        _raise_refused(exc)


async def _move(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    payload: MoveIn,
    principal: Principal,
    factory: async_sessionmaker[AsyncSession],
    *,
    admin: bool,
) -> dict[str, Any]:
    actors = _actors(principal, tenant_id, admin)
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            r = await _task_row(s, task_id)
            t = find(r["state"], payload.to_state, r["payment_model"])
            if t is None:
                raise ProblemHTTPException(
                    409,
                    f"A task cannot go from {LABELS[r['state']]} to "
                    f"{LABELS.get(payload.to_state, payload.to_state)} (Base Standard 4.3).",
                    "transition_not_allowed",
                )
            if t.actor == "payment":
                raise ProblemHTTPException(409, PAYMENT_NOTE, "transition_needs_payment")
            if t.actor == "quote":
                raise ProblemHTTPException(
                    409, "This happens when the client accepts the quote.", "transition_needs_quote"
                )
            if t.actor not in actors:
                raise ProblemHTTPException(
                    403, "Your role does not make this move.", "transition_not_yours"
                )
            reason = (payload.reason or "").strip() or None
            if t.reason_required and (reason is None or len(reason) < 10):
                raise ProblemHTTPException(
                    422, "Give the reason (at least 10 characters).", "reason_required"
                )
            await s.execute(
                text("UPDATE app.tasks SET state = :st, state_reason = :r WHERE id = :i"),
                {"st": payload.to_state, "r": reason, "i": task_id},
            )
            await record(
                s,
                "task.state_changed",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="task",
                resource_id=task_id,
                details={"from": r["state"], "to": payload.to_state, "reason": reason},
            )
            return await _detail(s, task_id, actors, staff_view=admin or "staff" in actors)
    except DBAPIError as exc:
        _raise_refused(exc)


@tenant_router.post("/{task_id}/transitions")
async def move_task(
    tenant_id: uuid.UUID, task_id: uuid.UUID, payload: MoveIn, principal: Reader, factory: Factory
) -> dict[str, Any]:
    return await _move(tenant_id, task_id, payload, principal, factory, admin=False)


# ----------------------------------------------------------------------------- admin routes
@admin_router.get("")
async def admin_list_tasks(
    tenant_id: uuid.UUID, principal: Admin, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        name = (
            await s.execute(text("SELECT name FROM app.tenants WHERE id = :t"), {"t": tenant_id})
        ).scalar()
        if name is None:
            raise ProblemHTTPException(404, "Not found.", "not_found")
        return {"client": {"tenant_id": str(tenant_id), "name": name}, "tasks": await _list(s)}


@admin_router.get("/{task_id}")
async def admin_get_task(
    tenant_id: uuid.UUID, task_id: uuid.UUID, principal: Admin, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        detail = await _detail(s, task_id, _actors(principal, tenant_id, True), staff_view=True)
        name = (
            await s.execute(text("SELECT name FROM app.tenants WHERE id = :t"), {"t": tenant_id})
        ).scalar()
    detail["client"] = {"tenant_id": str(tenant_id), "name": name}
    return detail


async def _prepare_quote(
    s: AsyncSession, tenant_id: uuid.UUID, task_id: uuid.UUID, payload: QuoteIn
) -> dict[str, Any]:
    r = await _task_row(s, task_id)
    eng = (
        (
            await s.execute(
                text(
                    "SELECT payment_model, fee_currency, terms FROM app.engagements WHERE id = :e"
                ),
                {"e": r["engagement_id"]},
            )
        )
        .mappings()
        .one()
    )
    cr_id = payload.change_request_id
    if cr_id is None and r["state"] != "draft":
        raise ProblemHTTPException(
            409, "The task quote is issued while the task is a draft.", "task_not_draft"
        )
    if cr_id is not None:
        st = (
            await s.execute(
                text("SELECT status FROM app.change_requests WHERE id = :c AND task_id = :k"),
                {"c": cr_id, "k": task_id},
            )
        ).scalar()
        if st not in ("open", "quoted"):
            raise ProblemHTTPException(
                409, "The change request is not open.", "change_request_closed"
            )
    if payload.pricing_model == "retainer_volume" and eng["payment_model"] != "retainer":
        raise ProblemHTTPException(
            422, "Retainer pricing needs a retainer engagement.", "pricing_model_mismatch"
        )
    pct = (
        Decimal(str(eng["terms"]["advance_percent"]))
        if eng["payment_model"] == "advance_balance"
        else None
    )
    figures = compute(payload.lines, pct)
    if figures["subtotal"] <= 0 and payload.pricing_model != "retainer_volume":
        raise ProblemHTTPException(422, "A quote above zero is needed.", "quote_zero")
    content = {
        "task_id": str(task_id),
        "change_request_id": None if cr_id is None else str(cr_id),
        "scope_version": r["scope_version"],
        "pricing_model": payload.pricing_model,
        "lines": figures["lines"],
        "factors": payload.factors.model_dump(),
        "includes": payload.includes.strip(),
        "requote_triggers": payload.requote_triggers.strip(),
        "currency": eng["fee_currency"],
        "subtotal": f"{figures['subtotal']:.2f}",
        "advance_percent": None if pct is None else f"{pct:.2f}",
        "advance_amount": None
        if figures["advance_amount"] is None
        else f"{figures['advance_amount']:.2f}",
        "valid_until": payload.valid_until.isoformat(),
    }
    return {
        "content": content,
        "sha": quote_sha256(content),
        "cr_id": cr_id,
        "pct": pct,
        "figures": figures,
    }


@admin_router.post("/{task_id}/quotes/preview")
async def preview_quote(
    tenant_id: uuid.UUID, task_id: uuid.UUID, payload: QuoteIn, principal: Admin, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        q = await _prepare_quote(s, tenant_id, task_id, payload)
    return {
        **q["content"],
        "pricing_model_title": PRICING_TITLES[payload.pricing_model],
        "quote_sha256": q["sha"],
    }


@admin_router.post("/{task_id}/quotes", status_code=201)
async def issue_quote(
    tenant_id: uuid.UUID, task_id: uuid.UUID, payload: QuoteIn, principal: Admin, factory: Factory
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            q = await _prepare_quote(s, tenant_id, task_id, payload)
            c = q["content"]
            quote_id = (
                await s.execute(
                    text(
                        "INSERT INTO app.quotes (tenant_id, task_id, change_request_id, "
                        "pricing_model, lines, factors, includes, requote_triggers, currency, "
                        "subtotal, advance_percent, advance_amount, valid_until, quote_sha256) "
                        "VALUES (:t, :k, :cr, :pm, CAST(:l AS jsonb), CAST(:f AS jsonb), :inc, "
                        ":rq, :cur, :sub, :pct, :adv, :vu, :h) RETURNING id"
                    ),
                    {
                        "t": tenant_id,
                        "k": task_id,
                        "cr": q["cr_id"],
                        "pm": c["pricing_model"],
                        "l": json.dumps(c["lines"]),
                        "f": json.dumps(c["factors"]),
                        "inc": c["includes"],
                        "rq": c["requote_triggers"],
                        "cur": c["currency"],
                        "sub": q["figures"]["subtotal"],
                        "pct": q["pct"],
                        "adv": q["figures"]["advance_amount"],
                        "vu": payload.valid_until,
                        "h": q["sha"],
                    },
                )
            ).scalar_one()
            await record(
                s,
                "quote.issued",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="quote",
                resource_id=quote_id,
                details={
                    "task_id": str(task_id),
                    "subtotal": c["subtotal"],
                    "currency": c["currency"],
                    "quote_sha256": q["sha"],
                },
            )
            detail = await _detail(s, task_id, _actors(principal, tenant_id, True), staff_view=True)
            return detail
    except DBAPIError as exc:
        _raise_refused(exc)


@admin_router.post("/{task_id}/quotes/{quote_id}/withdraw")
async def withdraw_quote(
    tenant_id: uuid.UUID,
    task_id: uuid.UUID,
    quote_id: uuid.UUID,
    principal: Admin,
    factory: Factory,
) -> dict[str, Any]:
    try:
        async with tenant_session(factory, tenant_id, principal.user_id) as s:
            done = (
                await s.execute(
                    text(
                        "UPDATE app.quotes SET status = 'withdrawn' WHERE id = :q AND task_id = :k "
                        "AND status = 'issued' RETURNING id"
                    ),
                    {"q": quote_id, "k": task_id},
                )
            ).first()
            if done is None:
                raise ProblemHTTPException(409, "No open quote to withdraw.", "quote_not_open")
            await record(
                s,
                "quote.withdrawn",
                actor_id=principal.user_id,
                tenant_id=tenant_id,
                resource_type="quote",
                resource_id=quote_id,
                details={"task_id": str(task_id)},
            )
            return await _detail(s, task_id, _actors(principal, tenant_id, True), staff_view=True)
    except DBAPIError as exc:
        _raise_refused(exc)


@admin_router.post("/{task_id}/transitions")
async def admin_move_task(
    tenant_id: uuid.UUID, task_id: uuid.UUID, payload: MoveIn, principal: Admin, factory: Factory
) -> dict[str, Any]:
    return await _move(tenant_id, task_id, payload, principal, factory, admin=True)
