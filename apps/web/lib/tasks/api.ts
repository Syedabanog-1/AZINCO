// Typed calls to the tasks API (Step 1.5, ADR-0026). The browser never computes a quote amount or
// decides a state: the API computes figures, the transition table decides moves, and the
// database checks both again.
import { apiCall } from "@/lib/auth/client";
import type { Service } from "@/lib/engagement/api";
import type { Invoice } from "@/lib/payments/api";

export type TaskState =
  | "draft"
  | "pending_advance"
  | "engagement_confirmed"
  | "in_escrow"
  | "awaiting_client_info"
  | "in_review"
  | "pending_balance_approval"
  | "pending_payment"
  | "completed_settled"
  | "disputed"
  | "cancelled"
  | "closed"
  | "archived";

export const STATE_TONE: Record<TaskState, "neutral" | "brand" | "ok" | "warn" | "fail" | "seal"> = {
  draft: "neutral",
  pending_advance: "warn",
  engagement_confirmed: "brand",
  in_escrow: "brand",
  awaiting_client_info: "warn",
  in_review: "seal",
  pending_balance_approval: "warn",
  pending_payment: "warn",
  completed_settled: "ok",
  disputed: "fail",
  cancelled: "neutral",
  closed: "neutral",
  archived: "neutral",
};

/** The five stages a client follows (Base Standard §4.1); terminal side states show separately. */
export const STAGES: { label: string; states: TaskState[] }[] = [
  { label: "Scope and quote", states: ["draft"] },
  { label: "Advance or confirmation", states: ["pending_advance", "engagement_confirmed"] },
  { label: "Work in progress", states: ["in_escrow", "awaiting_client_info"] },
  { label: "Review", states: ["in_review"] },
  { label: "Payment and release", states: ["pending_balance_approval", "pending_payment", "completed_settled", "archived"] },
];

export function stageIndex(state: TaskState): number {
  return STAGES.findIndex((s) => s.states.includes(state));
}

export type Task = {
  id: string;
  engagement_id: string;
  title: string;
  services: Service[];
  period_start: string;
  period_end: string;
  deadline: string | null;
  priority: "normal" | "rush";
  payment_model: "advance_balance" | "pay_on_completion" | "retainer";
  payment_model_title: string;
  state: TaskState;
  state_label: string;
  state_reason: string | null;
  state_changed_at: string;
  scope_version: number;
  processing_allowed: boolean;
  clock: { paused: boolean; paused_at: string | null; response_due_at: string | null; paused_seconds: number };
  approved_by_name: string | null;
  approved_at: string | null;
  created_at: string;
};

export type TaskListItem = Task & {
  required_missing: number;
  quote: { status: "issued" | "accepted"; subtotal: string } | null;
};

export type ChecklistItem = {
  id: string;
  code: string;
  title: string;
  hint: string;
  required: boolean;
  services: Service[];
  status: "needed" | "provided" | "not_applicable";
  note: string | null;
  documents: { document_id: string; file_name: string; attached_at: string }[];
};

export type QuoteLine = { description: string; quantity: string; unit_price: string; amount: string };

export type Quote = {
  id: string;
  version: number;
  change_request_id: string | null;
  status: "issued" | "accepted" | "declined" | "superseded" | "withdrawn";
  pricing_model: "per_document" | "fixed_fee" | "retainer_volume";
  pricing_model_title: string;
  lines: QuoteLine[];
  factors: Record<string, number | boolean>;
  includes: string;
  requote_triggers: string;
  currency: string;
  subtotal: string;
  advance_percent: string | null;
  advance_amount: string | null;
  valid_until: string;
  expired: boolean;
  quote_sha256: string;
  issued_by_name: string | null;
  issued_at: string;
  decided_by_name: string | null;
  decided_at: string | null;
  decline_reason: string | null;
};

export type ChangeRequest = {
  id: string;
  kind: "extra_scope" | "client_rework";
  description: string;
  status: "open" | "quoted" | "accepted" | "declined" | "withdrawn";
  quote_id: string | null;
  raised_at: string;
  decided_at: string | null;
};

export type Move = {
  to_state: TaskState;
  to_label: string;
  label: string;
  actor: string;
  reason_required: boolean;
  note?: string | null;
};

export type TaskDetail = {
  task: Task;
  client?: { tenant_id: string; name: string };
  engagement: {
    id: string;
    status: string;
    delivery_mode_title: string;
    payment_model: Task["payment_model"];
    payment_model_title: string;
    funds_handling: "ledger" | "segregated";
    fee_currency: string;
    period_start: string;
    period_end: string;
    services: Service[];
    advance_percent: string | null;
    response_period_days: number | null;
  };
  escrow_disclosure: string | null;
  checklist: {
    pack: { id: string; version: string; sha256: string; status: string };
    items: ChecklistItem[];
    required_missing: number;
    complete: boolean;
  };
  quotes: Quote[];
  invoices: Invoice[];
  change_requests: ChangeRequest[];
  history: { from_state: TaskState | null; to_state: TaskState; to_label: string; reason: string | null; by: string | null; at: string }[];
  moves: Move[];
  waiting_for: Move[];
  can: { edit_scope: boolean; attach: boolean; raise_change: boolean };
};

export type TaskList = {
  engagement: {
    id: string;
    services: Service[];
    period_start: string;
    period_end: string;
    payment_model: Task["payment_model"];
    payment_model_title: string;
    delivery_mode_title: string;
    fee_currency: string;
  } | null;
  tasks: TaskListItem[];
};

export type TaskInput = {
  title: string;
  services: Service[];
  period_start: string;
  period_end: string;
  deadline: string | null;
  priority: "normal" | "rush";
};

export type QuoteForm = {
  pricing_model: Quote["pricing_model"];
  lines: { description: string; quantity: string; unit_price: string }[];
  document_count: string;
  bank_accounts: string;
  entities: string;
  backlog_months: string;
  foreign_currency: boolean;
  payroll: boolean;
  inventory: boolean;
  rush: boolean;
  includes: string;
  requote_triggers: string;
  valid_until: string;
  change_request_id: string | null;
};

export type QuotePreview = {
  lines: QuoteLine[];
  subtotal: string;
  advance_percent: string | null;
  advance_amount: string | null;
  currency: string;
  pricing_model_title: string;
  quote_sha256: string;
};

export function isDecimal(value: string, maxPlaces = 4): boolean {
  const v = value.trim();
  if (v === "" || v.length > 20) return false;
  const parts = v.split(".");
  if (parts.length > 2) return false;
  const [whole = "", frac = ""] = parts;
  if (whole === "") return false;
  for (const ch of whole + frac) if (ch < "0" || ch > "9") return false;
  if (parts.length === 2 && frac.length === 0) return false;
  return frac.length <= maxPlaces;
}

function isWhole(value: string): boolean {
  const v = value.trim();
  if (v === "" || v.length > 7) return false;
  for (const ch of v) if (ch < "0" || ch > "9") return false;
  return true;
}

export function taskProblems(t: TaskInput, engagement: TaskList["engagement"]): string[] {
  const out: string[] = [];
  if (t.title.trim().length < 3) out.push("Give the task a title (at least 3 characters).");
  if (t.services.length === 0) out.push("Choose at least one service.");
  if (!t.period_start || !t.period_end) out.push("Give the period the task covers.");
  else if (t.period_end < t.period_start) out.push("The period ends before it starts.");
  else if (engagement && (t.period_start < engagement.period_start || t.period_end > engagement.period_end)) {
    out.push(`The engagement covers ${engagement.period_start} to ${engagement.period_end}.`);
  }
  return out;
}

export function quoteProblems(q: QuoteForm): string[] {
  const out: string[] = [];
  if (q.lines.length === 0) out.push("Add at least one line.");
  q.lines.forEach((l, i) => {
    if (l.description.trim().length < 3) out.push(`Line ${i + 1}: describe it.`);
    if (!isDecimal(l.quantity)) out.push(`Line ${i + 1}: the quantity is a number.`);
    if (!isDecimal(l.unit_price)) out.push(`Line ${i + 1}: the unit price is a number.`);
  });
  for (const key of ["document_count", "bank_accounts", "entities", "backlog_months"] as const) {
    if (!isWhole(q[key])) out.push(`${key.replaceAll("_", " ")}: a whole number.`);
  }
  if (q.includes.trim().length < 10) out.push("Say what the quote includes (at least 10 characters).");
  if (q.requote_triggers.trim().length < 10) out.push("Say what triggers a re-quote (at least 10 characters).");
  if (!q.valid_until) out.push("Give the date the quote is valid until.");
  return out;
}

export function quoteBody(q: QuoteForm): Record<string, unknown> {
  return {
    pricing_model: q.pricing_model,
    lines: q.lines.map((l) => ({
      description: l.description.trim(),
      quantity: l.quantity.trim(),
      unit_price: l.unit_price.trim(),
    })),
    factors: {
      document_count: Number(q.document_count),
      bank_accounts: Number(q.bank_accounts),
      entities: Number(q.entities),
      backlog_months: Number(q.backlog_months),
      foreign_currency: q.foreign_currency,
      payroll: q.payroll,
      inventory: q.inventory,
      rush: q.rush,
    },
    includes: q.includes.trim(),
    requote_triggers: q.requote_triggers.trim(),
    valid_until: q.valid_until,
    change_request_id: q.change_request_id,
  };
}

/** Thousands separators for a decimal string from the API; the digits themselves are unchanged. */
export function formatMoney(value: string, currency: string): string {
  const [whole = "0", frac = "00"] = value.split(".");
  let grouped = "";
  for (let i = 0; i < whole.length; i++) {
    if (i > 0 && (whole.length - i) % 3 === 0) grouped += ",";
    grouped += whole[i];
  }
  return `${currency} ${grouped}.${frac}`;
}

const t = (tenantId: string) => `tenants/${tenantId}/tasks`;
const a = (tenantId: string) => `platform/clients/${tenantId}/tasks`;

export type Viewer = "client" | "staff" | "admin";

export const tasksApi = {
  list: (tenantId: string) => apiCall<TaskList>(t(tenantId)),
  create: (tenantId: string, body: TaskInput) => apiCall<TaskDetail>(t(tenantId), { method: "POST", body }),
  get: (tenantId: string, id: string, viewer: Viewer) =>
    apiCall<TaskDetail>(viewer === "admin" ? `${a(tenantId)}/${id}` : `${t(tenantId)}/${id}`),
  update: (tenantId: string, id: string, body: TaskInput) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}`, { method: "PUT", body }),
  attach: (tenantId: string, id: string, itemId: string, documentId: string) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}/checklist/${itemId}/documents`, {
      method: "POST",
      body: { document_id: documentId },
    }),
  detach: (tenantId: string, id: string, itemId: string, documentId: string) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}/checklist/${itemId}/documents/${documentId}`, { method: "DELETE" }),
  markItem: (tenantId: string, id: string, itemId: string, status: "needed" | "not_applicable", note: string | null) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}/checklist/${itemId}/status`, { method: "POST", body: { status, note } }),
  acceptQuote: (tenantId: string, id: string, quoteId: string, sha: string) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}/quotes/${quoteId}/accept`, { method: "POST", body: { quote_sha256: sha } }),
  declineQuote: (tenantId: string, id: string, quoteId: string, reason: string) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}/quotes/${quoteId}/decline`, { method: "POST", body: { reason } }),
  raiseChange: (tenantId: string, id: string, kind: ChangeRequest["kind"], description: string) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}/change-requests`, { method: "POST", body: { kind, description } }),
  withdrawChange: (tenantId: string, id: string, crId: string) =>
    apiCall<TaskDetail>(`${t(tenantId)}/${id}/change-requests/${crId}/withdraw`, { method: "POST" }),
  move: (tenantId: string, id: string, viewer: Viewer, toState: TaskState, reason: string | null) =>
    apiCall<TaskDetail>(`${viewer === "admin" ? a(tenantId) : t(tenantId)}/${id}/transitions`, {
      method: "POST",
      body: { to_state: toState, reason },
    }),
  // platform administrators
  adminList: (tenantId: string) => apiCall<{ client: { tenant_id: string; name: string }; tasks: TaskListItem[] }>(a(tenantId)),
  previewQuote: (tenantId: string, id: string, body: Record<string, unknown>) =>
    apiCall<QuotePreview>(`${a(tenantId)}/${id}/quotes/preview`, { method: "POST", body }),
  issueQuote: (tenantId: string, id: string, body: Record<string, unknown>) =>
    apiCall<TaskDetail>(`${a(tenantId)}/${id}/quotes`, { method: "POST", body }),
  withdrawQuote: (tenantId: string, id: string, quoteId: string) =>
    apiCall<TaskDetail>(`${a(tenantId)}/${id}/quotes/${quoteId}/withdraw`, { method: "POST" }),
};
