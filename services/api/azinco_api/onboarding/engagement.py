"""Engagement letter generator (Base Standard §9.1, §3, §8.7; Phase 1 step 1.4).

The letter states: the services and delivery mode (BS §3), the working principle and AI disclosure
with the client's consent (BS §9.1), the Reviewer of Record, client duties, the advance and the
release of deliverables on settlement (BS §4.3, §5.1), data protection and the audit trail, and
governing law. Commercial terms (fees, refund, turnaround, revision allowance, liability,
termination, data return and retention) come from the quote and the counsel-approved terms of the
jurisdiction (GAP-LEG-01); this generator must not be used for a live client before those terms
are added and approved.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

REVIEWER_OF_RECORD = {
    "name": "Aun Ali Zaidi, FCMA",
    "qualification": "Fellow Chartered Management Accountant",
    "body": "Chartered Institute of Management Accountants (CIMA), United Kingdom",
}

DELIVERY_MODES = {
    "mode_a": "Mode A - Prepare and File",
    "mode_b": "Mode B - Prepare and Hand Over",
    "mode_c": "Mode C - Partner-Reviewed",
    "mode_d": "Mode D - Bookkeeping Only",
}
_MODE_TEXT = {
    "mode_a": "AZINCO prepares the returns and files them with the authority on the Client's "
    "behalf, where it is licensed and authorised to do so.",
    "mode_b": "AZINCO prepares reviewed working papers and draft returns and hands them to the "
    "Client. The Client, or the Client's adviser, files them with the authority.",
    "mode_c": "AZINCO prepares the work and a licensed partner in the Client's country reviews and "
    "signs the deliverables.",
    "mode_d": "AZINCO maintains the books and prepares management reports. Tax returns are not "
    "prepared or filed.",
}
_GOVERNING_LAW = {
    "PK": "the laws of the Islamic Republic of Pakistan",
    "GB": "the laws of England and Wales",
}


class EngagementLetterError(ValueError):
    """The letter cannot be generated for these details."""


def generate_engagement_letter(
    *,
    tenant_name: str,
    home_jurisdiction: str,
    base_currency: str,
    business_type: str,
    entity_type: str,
    delivery_mode: str = "mode_b",
    funds_handling: str = "ledger",
) -> tuple[str, str]:
    """Return (title, markdown text) of the engagement letter."""
    if delivery_mode not in DELIVERY_MODES:
        raise EngagementLetterError(f"unknown delivery mode {delivery_mode!r}")
    if delivery_mode == "mode_a":
        raise EngagementLetterError("Mode A (Prepare and File) is not enabled in any jurisdiction")
    law = _GOVERNING_LAW.get(home_jurisdiction)
    if law is None:
        raise EngagementLetterError(f"no approved governing-law clause for {home_jurisdiction!r}")
    if funds_handling not in {"ledger", "segregated"}:
        raise EngagementLetterError(f"unknown funds handling {funds_handling!r}")
    advance = (
        "The advance is recorded against the task; it is not held in a segregated client-money "
        "account."
        if funds_handling == "ledger"
        else "The advance is held in a segregated client-funds account until the task is approved."
    )
    ror = REVIEWER_OF_RECORD
    entity = entity_type.replace("_", " ").title()
    lines = [
        "# AZINCO Engagement Letter",
        "",
        f"**Client:** {tenant_name}  ",
        f"**Jurisdiction:** {home_jurisdiction}  ",
        f"**Entity and business type:** {entity} ({business_type.title()})  ",
        f"**Currency:** {base_currency}  ",
        f"**Date:** {datetime.now(UTC).strftime('%Y-%m-%d')}  ",
        f"**Delivery mode:** {DELIVERY_MODES[delivery_mode]}",
        "",
        "## 1. Services",
        "AZINCO provides bookkeeping, reconciliation, financial statements and tax consultancy "
        "in accordance with International Financial Reporting Standards (IFRS) and applicable "
        "international and local tax laws, for the periods and services set out in each accepted "
        "quote.",
        "",
        "## 2. Delivery mode",
        _MODE_TEXT[delivery_mode],
        "",
        "## 3. How the work is prepared - AI disclosure and consent",
        "AI prepares, deterministic code calculates, and a qualified Reviewer of Record approves "
        "before the Client receives any deliverable.",
        "",
        "- AI models read documents, extract data and propose categorisations. They do not "
        "approve or finalise any deliverable.",
        "- All amounts, totals, balances, tax and currency conversions are calculated by tested "
        "software, not by AI models.",
        "- The Client consents to the processing of its documents by the AI providers approved "
        "by AZINCO for this purpose.",
        "",
        "## 4. Reviewer of Record",
        f"- **Reviewer of Record:** {ror['name']}",
        f"- **Qualification:** {ror['qualification']}, {ror['body']}",
        "- Every deliverable is reviewed and approved by a qualified reviewer before release. "
        "High-value or high-risk work is also approved by a second qualified reviewer.",
        "",
        "## 5. Client responsibilities",
        "The Client provides complete, accurate and unaltered records (invoices, receipts, bank "
        "statements and other source documents) on time, answers queries promptly and gives "
        "access to the documents the work requires. Every accounting entry is linked to its "
        "source document.",
        "",
        "## 6. Fees, advance and release of deliverables",
        "- Work is priced in a quote accepted by the Client.",
        f"- Work starts after the agreed advance is received. {advance}",
        "- Final deliverables are released for download when the balance of the task invoice "
        "is paid.",
        "",
        "## 7. Confidentiality, data protection and records",
        "- Each client's data is kept in its own isolated workspace and encrypted in transit "
        "and at rest.",
        "- Every action on the Client's records is written to an append-only audit trail.",
        "- AZINCO keeps the Client's information confidential and uses it only to provide the "
        "services.",
        "",
        "## 8. Governing law",
        f"This letter is governed by {law}.",
        "",
        "---",
        "By signing electronically, the authorised signatory confirms that they have read and "
        "agree to the terms of this letter on behalf of the Client.",
    ]
    return f"Engagement Letter - {tenant_name}", "\n".join(lines)


def calculate_agreement_hash(
    content: str, signer_name: str, signer_title: str, signed_at: str
) -> str:
    """Computes a SHA-256 fingerprint for the signed engagement agreement."""
    payload = f"{content}\n---SIGNER---\n{signer_name}|{signer_title}|{signed_at}".encode()
    return hashlib.sha256(payload).hexdigest()
