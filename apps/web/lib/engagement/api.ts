// Typed calls to the engagement API (Step 1.4, ADR-0025).
// The browser never writes the letter: the API renders it from the approved template and the
// terms, and the client accepts exactly the text (and SHA-256) the API returned.
import { apiCall } from "@/lib/auth/client";

export const SERVICES = [
  "bookkeeping",
  "bank_reconciliation",
  "management_reports",
  "financial_statements",
  "payroll_records",
  "sales_tax_records",
  "income_tax_records",
] as const;
export type Service = (typeof SERVICES)[number];
export type DeliveryMode = "mode_a" | "mode_b" | "mode_c" | "mode_d";
export type PaymentModel = "advance_balance" | "pay_on_completion" | "retainer";
export type FundsHandling = "ledger" | "segregated";
export type EngagementStatus = "issued" | "accepted" | "withdrawn" | "superseded" | "terminated";

export const STATUS_LABEL: Record<EngagementStatus, string> = {
  issued: "Offered, awaiting the client",
  accepted: "In force",
  withdrawn: "Withdrawn",
  superseded: "Replaced",
  terminated: "Ended",
};
export const STATUS_TONE: Record<EngagementStatus, "ok" | "warn" | "neutral" | "fail" | "brand"> = {
  issued: "brand",
  accepted: "ok",
  withdrawn: "neutral",
  superseded: "neutral",
  terminated: "fail",
};

export type Signature = {
  signer_name: string;
  signer_title: string;
  signed_at: string;
  signature_sha256: string;
};

export type Engagement = {
  id: string;
  status: EngagementStatus;
  jurisdiction: string;
  services: Service[];
  period_start: string;
  period_end: string;
  delivery_mode: DeliveryMode;
  delivery_mode_title: string;
  payment_model: PaymentModel;
  payment_model_title: string;
  funds_handling: FundsHandling;
  fee_currency: string;
  terms: Record<string, string | number>;
  template: { id: string; version: string; sha256: string };
  letter_sha256: string;
  issued_at: string;
  offer_expires_at: string;
  accepted_at: string | null;
  ended_at: string | null;
  signature: Signature | null;
  letter_text?: string;
  expired?: boolean;
  // staff only
  production_ready?: boolean;
  issued_by_name?: string | null;
  end_reason?: string | null;
};

export type ClientEngagement = {
  offer: (Engagement & { letter_text: string; expired: boolean }) | null;
  in_force: (Engagement & { letter_text: string }) | null;
  acceptance: "pending" | "accepted" | "not_accepted";
};

export type PlatformClient = {
  tenant_id: string;
  name: string;
  jurisdiction: string;
  status: string;
  created_at: string;
  acceptance: "pending" | "accepted" | "not_accepted";
  engagement: "none" | "issued" | "accepted";
};

export type ModeOption = { code: DeliveryMode; title: string; available: boolean; reason: string | null };
export type BasisCheck = { policy: string; met: boolean; detail: string };

export type Workspace = {
  client: {
    tenant_id: string;
    name: string;
    status: string;
    jurisdiction: string;
    base_currency: string;
    business_type: string | null;
    entity_type: string | null;
  };
  acceptance: {
    decision: "accepted" | "rejected";
    decided_at: string;
    decided_by_name: string | null;
    final_band: "low" | "medium" | "high" | null;
    production_ready: boolean;
  } | null;
  can_issue: boolean;
  options: {
    services: { code: Service; title: string }[];
    payment_models: { code: PaymentModel; title: string }[];
    funds_handling: { code: FundsHandling; title: string; available: boolean }[];
    defaults: {
      fee_currency: string;
      invoice_due_days: number;
      turnaround_days: number;
      response_period_days: number;
      revision_rounds: number;
    };
    offer_valid_days: number;
  };
  availability: {
    jurisdiction: {
      code: string;
      name: string;
      filing_enabled: boolean;
      option_b_enabled: boolean;
      letter_wording: boolean;
    } | null;
    delivery_modes: ModeOption[];
    delivery_policy: { code: string; version: number | null; status: string };
    template: { id: string; version: string; sha256: string; status: string; approved: boolean };
    checks: BasisCheck[];
    production_ready: boolean;
  };
  offer: (Engagement & { letter_text: string }) | null;
  in_force: (Engagement & { letter_text: string }) | null;
  history: Engagement[];
};

/** What the admin form holds: every number is text until it is sent. */
export type TermsForm = {
  services: Service[];
  period_start: string;
  period_end: string;
  delivery_mode: DeliveryMode | "";
  payment_model: PaymentModel;
  funds_handling: FundsHandling;
  fee_currency: string;
  advance_percent: string;
  credit_limit: string;
  monthly_fee: string;
  included_documents: string;
  overage_rate: string;
  notice_days: string;
  invoice_due_days: string;
  turnaround_days: string;
  response_period_days: string;
  revision_rounds: string;
};

export type Preview = { letter_text: string; letter_sha256: string; draft: boolean; production_ready: boolean };

const NEEDS: Record<PaymentModel, readonly (keyof TermsForm)[]> = {
  advance_balance: ["advance_percent"],
  pay_on_completion: ["advance_percent", "credit_limit"],
  retainer: ["monthly_fee", "included_documents", "overage_rate", "notice_days"],
};

export const FIELD_LABEL: Partial<Record<keyof TermsForm, string>> = {
  advance_percent: "Advance (% of the quoted fee)",
  credit_limit: "Credit limit",
  monthly_fee: "Monthly fee",
  included_documents: "Documents included per month",
  overage_rate: "Fee per extra document",
  notice_days: "Notice period (days)",
};

/** Fields the chosen payment model uses (Base Standard §9.3). */
export function fieldsFor(model: PaymentModel): readonly (keyof TermsForm)[] {
  return NEEDS[model];
}

function isDecimal(value: string, maxPlaces: number): boolean {
  const v = value.trim();
  if (v === "" || v.length > 20) return false;
  const [whole, frac = "", ...rest] = v.split(".");
  if (rest.length > 0 || whole === undefined || whole === "") return false;
  for (const ch of whole + frac) if (ch < "0" || ch > "9") return false;
  return frac.length <= maxPlaces && (v.includes(".") ? frac.length > 0 : true);
}

function isWhole(value: string): boolean {
  const v = value.trim();
  if (v === "" || v.length > 6) return false;
  for (const ch of v) if (ch < "0" || ch > "9") return false;
  return true;
}

/** Problems a person can fix before sending. The API checks everything again. */
export function termsProblems(f: TermsForm): string[] {
  const out: string[] = [];
  if (f.services.length === 0) out.push("Choose at least one service.");
  if (!f.period_start || !f.period_end) out.push("Give the period the engagement covers.");
  else if (f.period_end < f.period_start) out.push("The period ends before it starts.");
  if (!f.delivery_mode) out.push("Choose a delivery mode.");
  if (f.fee_currency.length !== 3 || f.fee_currency.toUpperCase() !== f.fee_currency) {
    out.push("The fee currency is a three-letter code, such as PKR or GBP.");
  }
  for (const field of NEEDS[f.payment_model]) {
    const value = String(f[field]);
    const label = FIELD_LABEL[field] ?? field;
    const whole = field === "included_documents" || field === "notice_days";
    if (whole ? !isWhole(value) : !isDecimal(value, field === "advance_percent" ? 2 : 4)) {
      out.push(`${label}: enter a number.`);
    } else if (field === "advance_percent" && (Number(value) <= 0 || Number(value) > 100)) {
      out.push(`${label}: between 0 and 100.`);
    } else if (!whole && Number(value) <= 0) {
      out.push(`${label}: more than zero.`);
    }
  }
  for (const field of ["invoice_due_days", "turnaround_days", "response_period_days", "revision_rounds"] as const) {
    if (!isWhole(f[field])) out.push(`${field.replaceAll("_", " ")}: enter a whole number.`);
  }
  return out;
}

/** The request body: only the fields the payment model uses; decimals stay text. */
export function termsBody(f: TermsForm): Record<string, unknown> {
  const body: Record<string, unknown> = {
    services: f.services,
    period_start: f.period_start,
    period_end: f.period_end,
    delivery_mode: f.delivery_mode,
    payment_model: f.payment_model,
    funds_handling: f.funds_handling,
    fee_currency: f.fee_currency,
    invoice_due_days: Number(f.invoice_due_days),
    turnaround_days: Number(f.turnaround_days),
    response_period_days: Number(f.response_period_days),
    revision_rounds: Number(f.revision_rounds),
  };
  for (const field of NEEDS[f.payment_model]) {
    const v = String(f[field]).trim();
    body[field] = field === "included_documents" || field === "notice_days" ? Number(v) : v;
  }
  return body;
}

export type LetterBlock =
  | { kind: "title"; text: string }
  | { kind: "draft"; text: string }
  | { kind: "meta"; text: string }
  | { kind: "heading"; text: string }
  | { kind: "paragraph"; text: string }
  | { kind: "list"; items: string[] }
  | { kind: "rule" };

/** Split the stored letter text into blocks for display; the text itself is never changed. */
export function letterBlocks(text: string): LetterBlock[] {
  const out: LetterBlock[] = [];
  const lines = text.split("\n");
  let seenHeading = false;
  for (const line of lines) {
    if (line === "") continue;
    if (line.startsWith("# ")) out.push({ kind: "title", text: line.slice(2) });
    else if (line.startsWith("> ")) out.push({ kind: "draft", text: line.slice(2) });
    else if (line.startsWith("## ")) {
      seenHeading = true;
      out.push({ kind: "heading", text: line.slice(3) });
    } else if (line.startsWith("- ")) {
      const last = out[out.length - 1];
      if (last && last.kind === "list") last.items.push(line.slice(2));
      else out.push({ kind: "list", items: [line.slice(2)] });
    } else if (line === "---") out.push({ kind: "rule" });
    else out.push({ kind: seenHeading ? "paragraph" : "meta", text: line });
  }
  return out;
}

export function shortHash(h: string): string {
  return h.slice(0, 12);
}

export const engagementApi = {
  // client
  current: (t: string) => apiCall<ClientEngagement>(`tenants/${t}/engagement`),
  accept: (
    t: string,
    id: string,
    body: { signer_name: string; signer_title: string; letter_sha256: string; agree_terms: boolean; consent_ai: boolean },
  ) => apiCall<Engagement>(`tenants/${t}/engagement/${id}/accept`, { method: "POST", body }),
  // platform administrators
  clients: () => apiCall<{ clients: PlatformClient[] }>("platform/clients"),
  workspace: (t: string) => apiCall<Workspace>(`platform/clients/${t}/engagements`),
  preview: (t: string, body: Record<string, unknown>) =>
    apiCall<Preview>(`platform/clients/${t}/engagements/preview`, { method: "POST", body }),
  issue: (t: string, body: Record<string, unknown>) =>
    apiCall<Engagement>(`platform/clients/${t}/engagements`, { method: "POST", body }),
  end: (t: string, id: string, action: "withdraw" | "terminate", reason: string) =>
    apiCall<Engagement>(`platform/clients/${t}/engagements/${id}/${action}`, {
      method: "POST",
      body: { reason },
    }),
};
