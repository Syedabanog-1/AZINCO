// Typed calls to the KYC, risk, sanctions and acceptance APIs (ADR-0021 to ADR-0024).
// The browser never computes a score, a band or a match: it shows what the API computed.
import { apiCall } from "@/lib/auth/client";

// ----------------------------------------------------------------------------- parties
export const DECLARED_ROLES = [
  "individual",
  "proprietor",
  "partner",
  "member",
  "director",
  "shareholder",
  "authorised_signatory",
] as const;
export type DeclaredRole = (typeof DECLARED_ROLES)[number];

export const ROLE_LABEL: Record<DeclaredRole | "beneficial_owner", string> = {
  individual: "Individual",
  proprietor: "Proprietor",
  partner: "Partner",
  member: "Member",
  director: "Director",
  shareholder: "Shareholder",
  authorised_signatory: "Authorised signatory",
  beneficial_owner: "Beneficial owner",
};

export type Party = {
  id: string;
  party_kind: "person" | "organisation";
  full_name: string;
  roles: DeclaredRole[];
  ownership_percent: string | null;
  has_control: boolean;
  nationality: string | null;
  updated_at: string;
};

export type PartyInput = {
  party_kind: "person" | "organisation";
  full_name: string;
  roles: DeclaredRole[];
  ownership_percent: string | null;
  has_control: boolean;
  nationality: string | null;
};

// ----------------------------------------------------------------------------- checklist
export const CLIENT_TYPES = ["individual", "sole_proprietor", "partnership", "llp", "private_company"] as const;
export type ClientType = (typeof CLIENT_TYPES)[number];
export const CLIENT_TYPE_LABEL: Record<ClientType, string> = {
  individual: "Individual",
  sole_proprietor: "Sole proprietor",
  partnership: "Partnership",
  llp: "Limited liability partnership",
  private_company: "Private limited company",
};

/** Roles each client type accepts (mirrors the API's checklist engine). */
export const ROLES_FOR_TYPE: Record<ClientType, readonly DeclaredRole[]> = {
  individual: ["individual", "authorised_signatory"],
  sole_proprietor: ["proprietor", "authorised_signatory"],
  partnership: ["partner", "authorised_signatory"],
  llp: ["member", "authorised_signatory"],
  private_company: ["director", "shareholder", "authorised_signatory"],
};

export type FactValue = boolean | "pending";
export type Facts = { income_tax_registered?: FactValue; sales_tax_registered?: FactValue; firm_registered?: boolean };

export type RequirementState = "required" | "optional" | "not_applicable" | "registration_pending";
export type ItemStatus = "missing" | "submitted" | "verified" | "rejected" | "alternative_accepted" | "not_required";

export const ITEM_STATUS_LABEL: Record<ItemStatus, string> = {
  missing: "Needed",
  submitted: "Submitted, awaiting review",
  verified: "Verified",
  rejected: "Rejected, send a new one",
  alternative_accepted: "Alternative accepted",
  not_required: "Not required",
};
export const REQUIREMENT_LABEL: Record<RequirementState, string> = {
  required: "Required",
  optional: "Optional",
  not_applicable: "Not applicable",
  registration_pending: "Registration pending",
};

export type ChecklistItem = {
  id: string;
  code: string;
  title: string;
  party: { id: string; full_name: string } | null;
  requirement_state: RequirementState;
  basis: string;
  recency: "identity" | "registry_extract" | "proof_of_address" | null;
  accepted_forms: string[];
  source: string;
  status: ItemStatus;
  document_id: string | null;
  submitted_at: string | null;
  decided_at: string | null;
  decision_note: string | null;
  issued_on: string | null;
  expires_on: string | null;
};

export type Escalation = { code: string; party_id: string | null; detail: string };

export type PolicyCheck = { policy: string; active: boolean; matches: boolean; expects: string };
export type PolicyBasis = {
  production_ready: boolean;
  pack: { id: string; version: string; sha256: string; status: string; gaps?: string[] };
  policies: PolicyCheck[];
};

export type Checklist = {
  id: string;
  jurisdiction: string;
  client_type: ClientType;
  pack: { id: string; version: string; sha256: string };
  facts: Facts;
  beneficial_owners: string[];
  beneficial_ownership_rule: { threshold_percent: string; comparison: "gt" | "gte"; confirmed: boolean };
  escalations: Escalation[];
  generated_at: string;
  stale: boolean;
  production_ready_at_generation: boolean;
  summary: {
    items: number;
    by_status: Partial<Record<ItemStatus, number>>;
    outstanding_required: number | null;
    registration_pending: number;
    complete: boolean;
  };
  items: ChecklistItem[];
};

export type ChecklistResponse = { checklist: Checklist | null; policy_basis: PolicyBasis };

export type ItemDecision = {
  decision: "verify" | "reject" | "accept_alternative";
  note?: string;
  issued_on?: string;
  expires_on?: string;
};

// ----------------------------------------------------------------------------- PEP
export const PEP_CATEGORIES = [
  "none",
  "foreign",
  "domestic",
  "international_organisation",
  "associate_foreign",
  "associate_domestic",
] as const;
export type PepCategory = (typeof PEP_CATEGORIES)[number];
export const PEP_LABEL: Record<PepCategory, string> = {
  none: "Not a politically exposed person",
  foreign: "Foreign PEP (public office in another country)",
  domestic: "Domestic PEP (public office in the home country)",
  international_organisation: "Senior role in an international organisation",
  associate_foreign: "Family member or close associate of a foreign PEP",
  associate_domestic: "Family member or close associate of a domestic or international-organisation PEP",
};

export type PepDeclaration = { category: PepCategory; position: string | null; country: string | null; declared_at: string };
export type PepDetermination = {
  category: PepCategory;
  position: string | null;
  country: string | null;
  sources_note: string;
  determined_by: string;
  determined_at: string;
  risk_escalation: string | null;
};
export type PepInput = { category: PepCategory; position?: string; country?: string };

// ----------------------------------------------------------------------------- risk
export type Band = "low" | "medium" | "high";
export type RiskFactor = {
  code: string;
  title: string;
  weight: number;
  derived: boolean;
  options: { code: string; title: string; points: number }[];
};
export type FactorScore = {
  code: string;
  option: string;
  points: number;
  weight: number;
  source: "reviewer" | "derived" | "missing";
};
export type Assessment = {
  id: string;
  status: "prepared" | "confirmed" | "superseded";
  pack: { id: string; version: string; sha256: string };
  answers: Record<string, string>;
  flags: string[];
  factors: FactorScore[];
  total: number;
  score_band: Band;
  escalations: string[];
  final_band: Band;
  incomplete: boolean;
  prohibited: boolean;
  review_months: number;
  needs_second_reviewer: boolean;
  production_ready_at_preparation: boolean;
  rationale: string;
  prepared_by: string;
  prepared_at: string | null;
  confirmed_by: string | null;
  confirmed_at: string | null;
  next_review_due: string | null;
  stale: boolean;
};
export type RiskState = {
  confirmed: Assessment | null;
  prepared: Assessment | null;
  from_checklist: {
    checklist_id: string | null;
    values: Record<string, string>;
    escalations: string[];
    outstanding_required: number | null;
  };
  from_screening: { escalations: string[] };
  from_pep: { escalations: string[] };
  pack: {
    id: string;
    version: string;
    sha256: string;
    status: string;
    factors: RiskFactor[];
    bands: Record<Band, [number, number]>;
    periodic_review_months: Record<Band, number>;
    manual_escalations: { code: string; title: string; prohibits: boolean }[];
  };
  policy_basis: PolicyBasis;
};

export const ESCALATION_LABEL: Record<string, string> = {
  possible_sanctions_match: "Possible sanctions match",
  confirmed_sanctions_prohibition: "Confirmed sanctions prohibition",
  suspected_identity_fraud: "Suspected identity fraud",
  unresolved_beneficial_ownership: "Unresolved beneficial ownership",
  no_beneficial_owner_identified: "No beneficial owner identified",
  foreign_pep: "Foreign politically exposed person",
  domestic_or_io_pep: "Domestic or international-organisation PEP",
  prohibited_activity: "Prohibited activity",
  suspicious_source_of_funds: "Suspicious source of funds",
  missing_mandatory_kyc: "Mandatory KYC documents missing",
};

export function escalationLabel(code: string): string {
  return ESCALATION_LABEL[code] ?? code.replaceAll("_", " ");
}

// ----------------------------------------------------------------------------- sanctions
export type ListImport = {
  import_id: string;
  source: string;
  file_sha256: string;
  generated_on: string;
  imported_at: string;
  entries: number;
  names: number;
  out_of_date: boolean;
  normaliser_ok: boolean;
};
export type Candidate = {
  source: string;
  external_ref: string;
  entry_type: string;
  matched_name: string;
  primary_name: string;
  reference: string | null;
  regime: string | null;
  score: string;
};
export type ScreeningResult = {
  id: string;
  subject_kind: "client" | "party";
  party_id: string | null;
  subject_name: string;
  outcome: "no_match" | "possible_match";
  status: "no_match" | "open" | "false_positive" | "confirmed_match";
  candidates: Candidate[];
  decided_by: string | null;
  decided_at: string | null;
  decision_note: string | null;
};
export type SanctionsState = {
  lists: ListImport[];
  missing_sources: string[];
  policy_basis: PolicyBasis;
  run: null | {
    id: string;
    screened_by: string;
    screened_at: string;
    pack_sha256: string;
    imports: { import_id: string; source: string; file_sha256: string; generated_on: string; imported_at: string }[];
    subjects: number;
    possible_matches: number;
    open_matches: number;
    confirmed_matches: number;
    list_age_warning: boolean;
    production_ready_at_screening: boolean;
    rescreen_needed: boolean;
    results: ScreeningResult[];
  };
};
export const SOURCE_LABEL: Record<string, string> = {
  un_consolidated: "UN Security Council Consolidated List",
  uk_sanctions_list: "UK Sanctions List",
};

// ----------------------------------------------------------------------------- acceptance
export type AcceptanceCheck = { code: string; met: boolean; detail: string };
export type Decision = {
  id: string;
  decision: "accepted" | "rejected";
  final_band: Band | null;
  conflict_check: "no_conflict" | "conflict_managed";
  conflict_note: string | null;
  reason: string;
  basis_sha256: string;
  production_ready: boolean;
  jurisdiction: string | null;
  licence_status: string;
  decided_by: string;
  decided_by_name: string | null;
  decided_at: string;
};
export type AcceptanceDetail = {
  current_decision: Decision | null;
  checks: AcceptanceCheck[];
  ready_to_accept: boolean;
  needs_second_reviewer: boolean;
  gaps: string[];
  persons: {
    party_id: string;
    full_name: string;
    declaration: PepDeclaration | null;
    determination: PepDetermination | null;
  }[];
  basis: { production_ready: boolean; policies_ready: boolean; packs: Record<string, boolean> };
};
export const CHECK_LABEL: Record<string, string> = {
  kyc_checklist: "KYC documents",
  pep: "PEP declarations and determinations",
  sanctions: "Sanctions screening",
  risk: "Risk assessment",
  licence: "Your licence",
  four_eyes: "Second reviewer (high risk)",
};

// ----------------------------------------------------------------------------- calls
const t = (tenantId: string) => `tenants/${tenantId}`;

export const kycApi = {
  parties: (tenantId: string) => apiCall<{ parties: Party[] }>(`${t(tenantId)}/kyc/parties`),
  addParty: (tenantId: string, body: PartyInput) =>
    apiCall<Party>(`${t(tenantId)}/kyc/parties`, { method: "POST", body }),
  updateParty: (tenantId: string, partyId: string, body: PartyInput) =>
    apiCall<Party>(`${t(tenantId)}/kyc/parties/${partyId}`, { method: "PUT", body }),
  removeParty: (tenantId: string, partyId: string) =>
    apiCall<undefined>(`${t(tenantId)}/kyc/parties/${partyId}`, { method: "DELETE" }),

  checklist: (tenantId: string) => apiCall<ChecklistResponse>(`${t(tenantId)}/kyc/checklist`),
  generate: (tenantId: string, body: { client_type?: ClientType; facts: Facts }) =>
    apiCall<ChecklistResponse>(`${t(tenantId)}/kyc/checklist`, { method: "POST", body }),
  attach: (tenantId: string, itemId: string, documentId: string) =>
    apiCall<ChecklistItem>(`${t(tenantId)}/kyc/checklist/items/${itemId}/document`, {
      method: "POST",
      body: { document_id: documentId },
    }),
  decideItem: (tenantId: string, itemId: string, body: ItemDecision) =>
    apiCall<ChecklistItem>(`${t(tenantId)}/kyc/checklist/items/${itemId}/decision`, { method: "POST", body }),

  pep: (tenantId: string) =>
    apiCall<{
      persons: { party_id: string; full_name: string; roles: string[]; declaration: PepDeclaration | null }[];
    }>(`${t(tenantId)}/kyc/pep`),
  declare: (tenantId: string, partyId: string, body: PepInput) =>
    apiCall<unknown>(`${t(tenantId)}/kyc/pep/${partyId}/declaration`, { method: "PUT", body }),
  determine: (tenantId: string, partyId: string, body: PepInput & { note: string }) =>
    apiCall<unknown>(`${t(tenantId)}/kyc/pep/${partyId}/determination`, { method: "PUT", body }),

  risk: (tenantId: string) => apiCall<RiskState>(`${t(tenantId)}/risk`),
  prepareRisk: (tenantId: string, body: { answers: Record<string, string>; flags: string[]; rationale: string }) =>
    apiCall<Assessment>(`${t(tenantId)}/risk/assessments`, { method: "POST", body }),
  confirmRisk: (tenantId: string, assessmentId: string) =>
    apiCall<Assessment>(`${t(tenantId)}/risk/assessments/${assessmentId}/confirm`, { method: "POST" }),

  sanctions: (tenantId: string) => apiCall<SanctionsState>(`${t(tenantId)}/sanctions`),
  screen: (tenantId: string) => apiCall<SanctionsState>(`${t(tenantId)}/sanctions/screenings`, { method: "POST" }),
  decideResult: (tenantId: string, resultId: string, body: { decision: "false_positive" | "confirmed_match"; note: string }) =>
    apiCall<ScreeningResult>(`${t(tenantId)}/sanctions/results/${resultId}/decision`, { method: "POST", body }),

  acceptance: (tenantId: string) => apiCall<AcceptanceDetail>(`${t(tenantId)}/acceptance`),
  acceptanceStatus: (tenantId: string) =>
    apiCall<{ status: "pending" | "accepted" | "not_accepted"; decided_at: string | null }>(
      `${t(tenantId)}/acceptance/status`,
    ),
  decide: (
    tenantId: string,
    body: {
      decision: "accepted" | "rejected";
      conflict_check: "no_conflict" | "conflict_managed";
      conflict_note?: string;
      reason: string;
    },
  ) => apiCall<Decision>(`${t(tenantId)}/acceptance/decisions`, { method: "POST", body }),
};

// ----------------------------------------------------------------------------- pure helpers
/** "0" to "100", up to 4 decimal places. */
export function isPercent(value: string): boolean {
  const parts = value.split(".");
  if (parts.length > 2) return false;
  const [whole, frac = ""] = parts;
  const digits = (x: string) => x.length > 0 && [...x].every((c) => c >= "0" && c <= "9");
  if (!digits(whole) || whole.length > 3) return false;
  if (parts.length === 2 && (!digits(frac) || frac.length > 4)) return false;
  return Number(value) <= 100;
}

/** Party form check before sending (the API checks again). Returns the problems, if any. */
export function partyProblems(p: PartyInput, clientType: ClientType | null): string[] {
  const out: string[] = [];
  if (p.full_name.trim().length < 2) out.push("Enter the full name.");
  if (p.roles.length === 0) out.push("Choose at least one role.");
  if (clientType) {
    const allowed = new Set<DeclaredRole>(ROLES_FOR_TYPE[clientType]);
    const bad = p.roles.filter((r) => !allowed.has(r));
    if (bad.length) out.push(`${bad.map((r) => ROLE_LABEL[r]).join(", ")} does not apply to this client type.`);
  }
  if (p.party_kind === "organisation") {
    if (p.roles.some((r) => !["partner", "member", "shareholder"].includes(r)))
      out.push("An organisation can only be an owner (partner, member or shareholder).");
    if (p.has_control) out.push("Control is recorded for individuals only.");
  }
  if (p.ownership_percent !== null && p.ownership_percent !== "") {
    if (!isPercent(p.ownership_percent))
      out.push("Ownership is a percentage from 0 to 100 (up to 4 decimals).");
    else if (!p.roles.some((r) => ["proprietor", "partner", "member", "shareholder"].includes(r)))
      out.push("Ownership is recorded for owners only.");
  }
  if (p.nationality && !/^[A-Z]{2}$/.test(p.nationality)) out.push("Nationality is a two-letter country code, e.g. PK.");
  return out;
}

/** What the reviewer must record when verifying an item, from its recency rule. */
export function datesNeeded(recency: ChecklistItem["recency"]): { issued: boolean; expires: boolean } {
  if (recency === "identity") return { issued: false, expires: true };
  if (recency === "registry_extract" || recency === "proof_of_address") return { issued: true, expires: false };
  return { issued: false, expires: false };
}

export function shortHash(sha: string): string {
  return `${sha.slice(0, 12)}…`;
}

/** The API's per-item problems (a list of what is missing), as plain sentences. */
export function problemLines(problem: { errors?: { message?: string; msg?: string }[] }): string[] {
  return (problem.errors ?? []).map((e) => e.message ?? e.msg ?? "").filter((m) => m.length > 0);
}

const FACT_LABEL: Record<string, string> = {
  income_tax_registered: "income tax registration",
  sales_tax_registered: "sales tax / VAT registration",
  firm_registered: "firm registration",
};

/** Why a requirement applies, in words: "always", a role, or an answer the client gave. */
export function basisLabel(basis: string): string {
  if (basis === "always") return "Always needed";
  if (basis.startsWith("role:")) {
    const roles = basis
      .slice(5)
      .split(",")
      .map((r) => ROLE_LABEL[r as keyof typeof ROLE_LABEL] ?? r);
    return `Needed as ${roles.join(", ").toLowerCase()}`;
  }
  const [fact, value] = basis.split("=");
  const what = FACT_LABEL[fact] ?? fact;
  if (value === "true") return `Needed: ${what} declared`;
  if (value === "pending") return `Pending: ${what} applied for`;
  if (value === "false") return `Not needed: no ${what}`;
  return basis;
}
