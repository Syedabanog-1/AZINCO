"""The company registration number, for the Founder's eyes only (ADR-0029; BS §12).

* Only the account designated in the database gets anything but 404; a Platform Admin does not.
* Saving and showing each need a fresh authenticator code, on top of an MFA-verified session.
  Five wrong codes lock the record for 15 minutes.
* The status answer never contains the number or any part of it. Every save, show and wrong code is
  written to the audit trail, without the number.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth import mfa
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    get_settings_dep,
    require_mfa_satisfied,
)
from azinco_api.auth.service import Principal
from azinco_api.core.config import Settings
from azinco_api.db.tenancy import tenant_session
from azinco_api.founder import crypto

KIND = "company_registration_number"
MAX_WRONG_CODES = 5
NO_STORE = "no-store"

router = APIRouter(
    prefix="/api/v1/platform/founder/company-registration",
    tags=["founder"],
    dependencies=[Depends(csrf_protect)],
)
Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


async def require_founder(
    principal: Annotated[Principal, Depends(require_mfa_satisfied)], factory: Factory
) -> Principal:
    async with tenant_session(factory, None, principal.user_id) as s:
        found = await s.scalar(
            text("SELECT true FROM app.founder WHERE user_id = :u"), {"u": principal.user_id}
        )
    if not found:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    if not principal.mfa_verified:
        raise ProblemHTTPException(
            403, "This action needs a verified MFA session.", "mfa_step_up_required"
        )
    return principal


Founder = Annotated[Principal, Depends(require_founder)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: SecretStr = Field(max_length=12)


class SaveIn(_In):
    registration_number: SecretStr = Field(max_length=32)


class StatusOut(BaseModel):
    recorded: bool
    updated_at: datetime | None


class NumberOut(BaseModel):
    registration_number: str


async def _check_code(
    factory: async_sessionmaker[AsyncSession], settings: Settings, p: Principal, code: SecretStr
) -> None:
    """Commit a wrong attempt before answering, so that it always counts."""
    async with tenant_session(factory, None, p.user_id) as s:
        # Locks the row: parallel guesses are counted one after another.
        locked = await s.scalar(
            text("SELECT COALESCE(locked_until > now(), false) FROM app.founder FOR UPDATE")
        )
        ok = False
        if not locked:
            enc = await s.scalar(
                text("SELECT mfa_secret_enc FROM app.users WHERE id = :u"), {"u": p.user_id}
            )
            secret = mfa.decrypt_secret(settings.mfa_encryption_key, enc) if enc else None
            ok = secret is not None and mfa.verify_code(secret, code.get_secret_value())
            await s.execute(
                text(
                    "UPDATE app.founder SET failed_codes = 0, locked_until = NULL"
                    if ok
                    else "UPDATE app.founder SET "
                    "failed_codes = CASE WHEN failed_codes + 1 >= :m THEN 0 "
                    "ELSE failed_codes + 1 END, "
                    "locked_until = CASE WHEN failed_codes + 1 >= :m "
                    "THEN now() + interval '15 minutes' ELSE NULL END"
                ),
                {} if ok else {"m": MAX_WRONG_CODES},
            )
        if not ok:
            await record(
                s,
                "founder.record.code_refused",
                actor_id=p.user_id,
                resource_type="founder_record",
                resource_id=KIND,
                details={"locked": bool(locked)},
            )
    if locked:
        raise ProblemHTTPException(
            429, "Too many wrong codes. Try again in 15 minutes.", "founder_record_locked"
        )
    if not ok:
        raise ProblemHTTPException(403, "That authenticator code is not valid.", "mfa_code_invalid")


def _unavailable(exc: crypto.FounderKeyError) -> ProblemHTTPException:
    return ProblemHTTPException(
        503, "The encryption key for this record is not available.", "founder_key_unavailable"
    )


@router.get("", response_model=StatusOut)
async def status(founder: Founder, factory: Factory, response: Response) -> StatusOut:
    response.headers["Cache-Control"] = NO_STORE
    async with tenant_session(factory, None, founder.user_id) as s:
        at = await s.scalar(
            text("SELECT updated_at FROM app.founder_records WHERE kind = :k"), {"k": KIND}
        )
    return StatusOut(recorded=at is not None, updated_at=at)


@router.put("", status_code=204)
async def save(body: SaveIn, founder: Founder, factory: Factory, settings: SettingsDep) -> Response:
    number = crypto.normalise_registration_number(body.registration_number.get_secret_value())
    if number is None:
        raise ProblemHTTPException(
            422,
            "Enter 13 digits for an individual, or 7 to 8 digits for a company or AOP.",
            "invalid_registration_number",
        )
    await _check_code(factory, settings, founder, body.code)
    try:
        sealed = crypto.encrypt(settings.founder_data_key, KIND, founder.user_id, number)
    except crypto.FounderKeyError as exc:
        raise _unavailable(exc) from exc
    async with tenant_session(factory, None, founder.user_id) as s:
        await s.execute(
            text(
                "INSERT INTO app.founder_records (kind, ciphertext, updated_by) "
                "VALUES (:k, :c, :u) ON CONFLICT (kind) DO UPDATE "
                "SET ciphertext = EXCLUDED.ciphertext, updated_by = EXCLUDED.updated_by, "
                "updated_at = now()"
            ),
            {"k": KIND, "c": sealed, "u": founder.user_id},
        )
        await record(
            s,
            "founder.record.saved",
            actor_id=founder.user_id,
            resource_type="founder_record",
            resource_id=KIND,
        )
    return Response(status_code=204)


@router.post("/show", response_model=NumberOut)
async def show(
    body: _In, founder: Founder, factory: Factory, settings: SettingsDep, response: Response
) -> NumberOut:
    response.headers["Cache-Control"] = NO_STORE
    await _check_code(factory, settings, founder, body.code)
    # The audit event commits before the number leaves: it is never shown without a record.
    async with tenant_session(factory, None, founder.user_id) as s:
        sealed = await s.scalar(
            text("SELECT ciphertext FROM app.founder_records WHERE kind = :k"), {"k": KIND}
        )
        if sealed is None:
            raise ProblemHTTPException(404, "No number is recorded yet.", "not_recorded")
        try:
            number = crypto.decrypt(settings.founder_data_key, KIND, founder.user_id, sealed)
        except crypto.FounderKeyError as exc:
            raise _unavailable(exc) from exc
        await record(
            s,
            "founder.record.shown",
            actor_id=founder.user_id,
            resource_type="founder_record",
            resource_id=KIND,
        )
    return NumberOut(registration_number=number)
