# ADR-0025: Engagements and the engagement letter

| Field | Value |
|---|---|
| Status | Accepted (implemented 2026-12-20, Phase 1 Step 1.4; migration 0019) |
| Date | 2026-12-20 |
| Base Standard | §9.1 (letter signed before work, with all listed clauses), §9.3 (payment model chosen by the Platform Admin and written into the letter), §3 (delivery modes; Mode A only where licensed and authorised), §5.3 (Option A ledger default, Option B disabled until approved), §9.4, §9.5, §9.6 (acceptance before work), §8.7, §12, Appendix A (letter wording confirmed by local counsel) |
| Related | ADR-0024 (acceptance), ADR-0020 (policy registry), delivery-mode matrix (GAP-LEG-01), policies DEL-01, DEL-02, new ENG-01 |
| Decided by | Founder (2026-12-20): the Platform Admin issues the letter; the pre-acceptance signing step from Step 1.1 is removed |
| Label | [Source] the clauses, order and controls; [Recommended] the design below |

## Context

Step 1.1 had the client sign a fixed letter straight after the business profile, before KYC and
acceptance, and that signature activated the organisation. The Base Standard order is acceptance
(§9.6) and then the engagement letter (§9.1), with the payment model set by the Platform Admin
(§9.3) and the delivery mode limited to what is approved for the country (§3, GAP-LEG-01).

## Decision

1. **Order.** Profile → KYC and acceptance → engagement letter → work. The old
   `/onboarding/engagement-letter` and `/onboarding/sign-agreement` endpoints are removed. Rows in
   `app.agreements` stay as history and do not count as an engagement. Entity set-up now needs an
   engagement in force (`engagement_required`).
2. **Template, not code.** The wording is `rule-packs/engagement/letter/v1/template.json`: one
   section per §9.1 clause (plus §9.4 scope change and §9.5 response period), blocks for each
   delivery mode, payment model and funds-handling option, services with their deliverables, and
   governing law and dispute forum for PK and GB. It is validated on load and identified by its
   SHA-256. New policy **ENG-01** (counsel + founder) must be active and name that hash. Until
   then every letter carries a DRAFT banner and is for testing only.
3. **Terms (Platform Admin).** The admin chooses the services, the period (at most three years), the
   delivery mode, the payment model with its own fields (advance % / credit limit / monthly fee,
   included documents, overage rate, notice), the funds handling, the fee currency, invoice due
   days, turnaround target, client response period and revision rounds. Money is `Decimal`, stored
   as text. The letter is rendered by code from the template and the terms. No figure comes from a
   model.
4. **What may be offered.** Delivery modes come from DEL-02 (launch modes per jurisdiction; the
   draft currently says B and D for PK and GB). Mode A also needs `jurisdictions.filing_enabled`,
   and segregated funds need `option_b_enabled`. Both start false, and the runtime cannot change
   them. In production, issuing needs ENG-01, DEL-02 and the acceptance decision to rest on active
   policies.
5. **Engagement record.** `app.engagements` keeps the terms, letter text and SHA-256, the template
   reference, the acceptance decision it rests on, the issuer and an approval basis. The status flow:
   - issued → accepted, but only through the client's signature;
   - issued → withdrawn or superseded (by a new offer);
   - accepted → superseded (by a newly accepted letter) or terminated, with a reason.

   An offer is open for 30 days. There is one open offer and one engagement in force per client.
6. **E-acceptance.** A client owner accepts by giving name and title, the letter SHA-256 they saw,
   and two separate consents (terms, AI processing). The database records hashes of the IP address
   and of the browser, the time, and a signature SHA-256 that it computes itself. On acceptance the
   database activates the organisation. Signatures are never changed or deleted.
7. **Database guards.** The database refuses each of the following, whatever the API sends:
   - an issuer who is not a platform admin;
   - a client whose current decision is not `accepted`;
   - Mode A while filing is disabled, or Option B while it is disabled;
   - a letter whose hash does not match its text;
   - a status change that is not allowed;
   - a signer who is not an owner, an expired or replaced letter, a different hash, or a changed
     acceptance.

   `app.engagement_in_force(tenant)` (accepted engagement and the client still accepted) is ready
   for Step 1.5.
8. **Client list for admins.** `app.platform_client_overview()` is a SECURITY DEFINER function for
   platform admins only. It is backed by SELECT policies for the function owner on tenants,
   acceptance decisions and engagements, the same pattern as the auth functions on users.
9. **Screens.** The admin console lists the clients. Each client has an engagement page with
   availability, approval basis, the terms form, preview, issue, withdraw or end, and history. The
   client page `/engagement` shows the letter and the acceptance form.

## Consequences

- No client can reach work or entity set-up without acceptance and an accepted letter, in that
  order.
- Legal wording is a governed, hashed file. Counsel approves a version, not a code change.
- Open: counsel review of the wording per jurisdiction (GAP-LEG-01, LEG-02, ENG-01). The liability
  cap and refund clause are [Recommended] wording for counsel to confirm. Mode C needs a local
  partner and a DEL-02 change. Approval-gated admin paths for `filing_enabled` and
  `option_b_enabled` come in Step 1.15.
