"""Read approved policies, and the production gate (Step 1.3a; migration 0014).

Platform features (KYC checklists, the risk engine, sanctions screening, monitoring) read their
rules through `active_policy()`. It returns only an ACTIVE, effective version, so a draft
proposal can never act as an approved rule. Features may run on draft settings in development
and testing, but must report `production_ready = False` while the policy they rely on is not
active, and live client onboarding stays closed until every policy in `PRODUCTION_REQUIRED`
is active (Base Standard §8.7, §15).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Policies that must be ACTIVE before real clients are onboarded (KYC Policy v1.1 s10;
# Security and Legal Review Response v1.1 s10).
PRODUCTION_REQUIRED: tuple[str, ...] = (
    "KYC-01",
    "KYC-02",
    "KYC-03",
    "KYC-04",
    "KYC-05",
    "RISK-01",
    "RISK-02",
    "RISK-03",
    "SAN-01",
    "PEP-01",
    "AML-01",
    "AML-02",
    "SEC-01",
    "SEC-02",
    "DEL-02",
    "LEG-01",
    "ENG-01",
)


@dataclass(frozen=True)
class ActivePolicy:
    code: str
    version: int
    content: dict[str, Any]
    effective_from: date


async def active_policy(session: AsyncSession, code: str) -> ActivePolicy | None:
    """The ACTIVE, effective version of `code`, or None (never a draft)."""
    row = (
        (
            await session.execute(
                text("SELECT code, version, content, effective_from FROM app.active_policy(:code)"),
                {"code": code},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return ActivePolicy(
        code=row["code"],
        version=row["version"],
        content=dict(row["content"]),
        effective_from=row["effective_from"],
    )


async def production_readiness(session: AsyncSession) -> dict[str, Any]:
    """Which required policies are active; `ready` only when all of them are."""
    items = []
    for code in PRODUCTION_REQUIRED:
        found = await active_policy(session, code)
        items.append(
            {
                "code": code,
                "active": found is not None,
                "version": found.version if found else None,
                "effective_from": found.effective_from.isoformat() if found else None,
            }
        )
    return {"ready": all(i["active"] for i in items), "policies": items}
