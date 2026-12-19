"""Is a KYC document pack approved for real clients? (Step 1.3b, ADR-0020, ADR-0021).

A pack may be used in development on its own, but a checklist counts for a real client only when
the ACTIVE versions of the policies it rests on say exactly what the pack says:

* KYC-02 names the pack: `{"document_pack": {"id", "version", "sha256"}}`;
* KYC-03 has the same beneficial-ownership threshold;
* KYC-05 has the same recency limits.

Anything else (a draft policy, a different pack, a changed file) gives `production_ready = False`.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from azinco_api.kyc.pack import KycPack
from azinco_api.policy.gate import active_policy


def _same_decimal(a: object, b: str) -> bool:
    try:
        return Decimal(str(a)) == Decimal(b)
    except (InvalidOperation, ValueError):
        return False


async def production_basis(session: AsyncSession, pack: KycPack) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    kyc02 = await active_policy(session, "KYC-02")
    named = (kyc02.content.get("document_pack") if kyc02 else None) or {}
    checks.append(
        {
            "policy": "KYC-02",
            "active": kyc02 is not None,
            "matches": kyc02 is not None and named == pack.reference,
            "expects": "document_pack equal to this pack's id, version and SHA-256",
        }
    )

    kyc03 = await active_policy(session, "KYC-03")
    checks.append(
        {
            "policy": "KYC-03",
            "active": kyc03 is not None,
            "matches": kyc03 is not None
            and _same_decimal(
                kyc03.content.get("beneficial_owner_threshold_percent"),
                pack.beneficial_ownership.threshold_percent,
            ),
            "expects": "the same beneficial-ownership threshold",
        }
    )

    kyc05 = await active_policy(session, "KYC-05")
    rec = pack.recency
    checks.append(
        {
            "policy": "KYC-05",
            "active": kyc05 is not None,
            "matches": kyc05 is not None
            and kyc05.content.get("identity_document_must_be_unexpired")
            == rec.identity_must_be_unexpired
            and kyc05.content.get("registry_extract_max_age_days")
            == rec.registry_extract_max_age_days
            and kyc05.content.get("proof_of_address_max_age_days")
            == rec.proof_of_address_max_age_days,
            "expects": "the same document recency limits",
        }
    )
    return {
        "production_ready": all(c["active"] and c["matches"] for c in checks),
        "pack": {**pack.reference, "status": pack.status},
        "policies": checks,
    }
