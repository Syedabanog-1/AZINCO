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
from azinco_api.kyc.risk import RiskPack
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


async def risk_production_basis(session: AsyncSession, pack: RiskPack) -> dict[str, Any]:
    """`production_ready` only when RISK-01/02/03 are ACTIVE and say what the risk pack says.

    RISK-01 must also name the pack (id, version, SHA-256), because the points per answer are
    part of the pack, not of the policy text.
    """
    checks: list[dict[str, Any]] = []
    risk01 = await active_policy(session, "RISK-01")
    c1 = risk01.content if risk01 else {}
    checks.append(
        {
            "policy": "RISK-01",
            "active": risk01 is not None,
            "matches": risk01 is not None
            and c1.get("scoring_pack") == pack.reference
            and c1.get("factors") == {f.code: f.weight for f in pack.factors}
            and c1.get("bands") == {b: list(r) for b, r in pack.bands.items()}
            and c1.get("missing_information_scores_zero") == pack.missing_information_scores_zero,
            "expects": "scoring_pack naming this pack, and the same weights and bands",
        }
    )
    risk02 = await active_policy(session, "RISK-02")
    c2 = risk02.content if risk02 else {}
    checks.append(
        {
            "policy": "RISK-02",
            "active": risk02 is not None,
            "matches": risk02 is not None
            and c2.get("periodic_review_months") == dict(pack.periodic_review_months)
            and c2.get("high_risk_needs_second_reviewer") == pack.high_risk_needs_second_reviewer,
            "expects": "the same review periods and second-reviewer rule",
        }
    )
    risk03 = await active_policy(session, "RISK-03")
    c3 = risk03.content if risk03 else {}
    listed = c3.get("escalations")
    checks.append(
        {
            "policy": "RISK-03",
            "active": risk03 is not None,
            "matches": risk03 is not None
            and isinstance(listed, list)
            and sorted(listed) == sorted(e.code for e in pack.escalations),
            "expects": "the same mandatory escalations",
        }
    )
    return {
        "production_ready": all(c["active"] and c["matches"] for c in checks),
        "pack": {**pack.reference, "status": pack.status},
        "policies": checks,
    }
