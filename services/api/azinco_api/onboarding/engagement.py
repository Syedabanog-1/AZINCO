"""Engagement letter template generator (Blueprint Part 1 §1.2, Base Standard §9.1).

Enforces mandatory legal and regulatory clauses:
1. Scope of professional services.
2. Delivery mode (Mode B: Human Reviewer approves every item).
3. Reviewer of Record disclosure: Aun Ali Zaidi, FCMA - CIMA (UK) (DEC-13).
4. AI Disclosure & Consent ("AI prepares -> deterministic code calculates -> a qualified Reviewer of Record approves").
5. Deliverables lock rule (outputs unlock upon balance settlement).
6. Client responsibilities & source evidence requirements.
7. Confidentiality, data protection, and dispute resolution.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime


REVIEWER_OF_RECORD = {
    "name": "Aun Ali Zaidi, FCMA",
    "qualification": "Fellow Chartered Management Accountant",
    "body": "Chartered Institute of Management Accountants (CIMA UK)",
    "status": "Verified",
}


def generate_engagement_letter(
    *,
    tenant_name: str,
    home_jurisdiction: str,
    base_currency: str,
    business_type: str,
    entity_type: str,
    delivery_mode: str = "Mode B (Human Review of Everything)",
) -> tuple[str, str]:
    """Generates (title, text_content) of the binding engagement letter."""
    governing_law = (
        "the laws of England and Wales"
        if home_jurisdiction == "GB"
        else "the laws of the Islamic Republic of Pakistan"
    )
    title = f"Professional Services Engagement Letter - {tenant_name}"

    content = f"""# AZINCO PROFESSIONAL SERVICES ENGAGEMENT AGREEMENT

**Client Organisation:** {tenant_name}
**Jurisdiction:** {home_jurisdiction}
**Entity Classification:** {entity_type.replace('_', ' ').title()} ({business_type.title()})
**Operating Currency:** {base_currency}
**Effective Date:** {datetime.now(UTC).strftime('%Y-%m-%d')}
**Delivery Mode:** {delivery_mode}

---

## 1. SCOPE OF SERVICES
AZINCO ("the Platform") shall provide autonomous bookkeeping, double-entry general ledger accounting, periodic financial reporting, bank reconciliations, and tax preparation services to the Client Organisation under the supervision of a licensed Reviewer of Record.

## 2. GOVERNING PRINCIPLES & AI DISCLOSURE
The Client expressly acknowledges and consents to the Platform's operational architecture:
> **AI prepares -> deterministic code calculates -> a qualified Reviewer of Record approves -> the client receives deliverables.**

- Artificial intelligence and machine learning models assist solely in document ingestion, data extraction, categorization proposals, and preliminary analysis.
- **Authoritative figures, financial calculations, tax splits, and double-entry postings are calculated exclusively by audited, deterministic code.**
- Artificial intelligence models never approve or finalize deliverables.

## 3. PROFESSIONAL OVERSIGHT & REVIEWER OF RECORD
In accordance with professional standards and owner directive DEC-13, all accounting outputs, trial balances, and sign-offs are supervised and approved by a qualified Reviewer of Record:
- **Lead Reviewer:** {REVIEWER_OF_RECORD['name']}
- **Professional Credential:** {REVIEWER_OF_RECORD['qualification']}, {REVIEWER_OF_RECORD['body']}
- **Supervisory Standard:** Every financial deliverable undergoes four-eyes or primary professional review before release to the Client.

## 4. DELIVERY MODE & CLIENT DUTIES
- **Delivery Mode:** Operations are conducted under **Mode B (Full Human Verification)**. Automated unreviewed filings are strictly prohibited.
- **Client Duties:** The Client agrees to provide authentic, unaltered source records (invoices, receipts, bank statements) in a timely manner. Every journal entry in the platform links to verifiable source evidence.

## 5. FEES, ADVANCE PAYMENTS & DELIVERABLES LOCK
- Services are billed according to agreed task quotes. Work commences upon payment of an agreed advance deposit.
- **Deliverables Lock Rule:** In accordance with platform governance, certified deliverables (official general ledgers, trial balances, balance sheets, and tax packs) are generated and previewed securely, unlocking for final download upon complete settlement of task invoices.

## 6. DATA PRIVACY, AUDIT TRAIL & CONFIDENTIALITY
- All client financial records and tenant data are isolated at the database level with Row-Level Security (RLS) and encrypted at rest.
- Every state mutation, document upload, reviewer approval, and system operation is written to an immutable, append-only, SHA-256 hash-chained audit log.
- Platform telemetry adheres to strict confidential non-disclosure standards.

## 7. GOVERNING LAW & DISPUTE RESOLUTION
This Agreement shall be governed by and construed in accordance with {governing_law}. Any disputes arising under or in connection with this Agreement shall be settled amicably or referred to binding arbitration in the relevant jurisdiction.

---
*By submitting the electronic signature below, the authorised signatory confirms that they have read, understood, and agreed to all terms, clauses, and disclosures contained herein.*
"""
    return title, content.strip()


def calculate_agreement_hash(content: str, signer_name: str, signer_title: str, signed_at: str) -> str:
    """Computes a SHA-256 fingerprint for the signed engagement agreement."""
    payload = f"{content}\n---SIGNER---\n{signer_name}|{signer_title}|{signed_at}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
