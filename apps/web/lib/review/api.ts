"use client";

// Typed calls to the reviewer API (ADR-0018). Amounts stay exact decimal strings end to end.
import { apiCall, type Result } from "@/lib/auth/client";

export type JournalStatus = "draft" | "posted" | "reversed" | "discarded";

export type JournalHead = {
  id: string;
  entity_id: string;
  journal_date: string;
  description: string;
  status: JournalStatus;
  source: string;
  created_at: string;
  journal_no: number | null;
  posted_at: string | null;
};

export type QueueItem = JournalHead & { line_count: number; total: string; open_queries: number };

export type JournalLine = {
  line_no: number;
  account_code: string;
  account_name: string;
  account_class: string;
  debit: string;
  credit: string;
  currency: string;
  evidence_type: string;
  document_id: string | null;
  memo: string | null;
};

export type Evidence = {
  type: "opening_trial_balance";
  document_id: string;
  file_name: string;
  content_sha256: string;
  content: string;
  opening_date: string;
  total_debit: string;
  total_credit: string;
  currency: string;
  template_version: string;
  warnings: string[];
  uploaded_at: string;
};

export type Query = {
  id: string;
  journal_id: string;
  kind: "client_question" | "escalation";
  status: "open" | "answered" | "resolved";
  message: string;
  raised_by: string;
  raised_at: string;
  response: string | null;
  responded_by: string | null;
  responded_at: string | null;
};

export type Approval = {
  id: string;
  approver_name: string;
  approver_role: string;
  licence_status: string;
  licence_id: string | null;
  jurisdiction: string | null;
  subject_hash: string | null;
  comment: string | null;
  decided_at: string;
};

export type JournalDetail = {
  journal: JournalHead;
  revision: {
    replaces_journal_id: string | null;
    reason: string | null;
    edited_at: string | null;
    replaced_by_journal_id: string | null;
  };
  queries: Query[];
  totals: { debit: string; credit: string; balanced: boolean };
  lines: JournalLine[];
  evidence: Evidence[];
  approvals: Approval[];
};

export type Period = { id: string; entity_id: string; start_date: string; end_date: string; status: string };

export type Licence = {
  id: string;
  professional_body: string;
  licence_number: string;
  jurisdiction: string;
  valid_from: string;
  valid_until: string | null;
  status: "pending" | "verified" | "revoked";
  usable_for_approval: boolean;
  verified_at: string | null;
  decision_note: string | null;
  created_at: string;
};

export type Account = { entity_id: string; code: string; name: string; account_class: string; is_suspense: boolean };

export type EditLine = {
  account_code: string;
  debit: string;
  credit: string;
  memo: string | null;
  from_line: number | null;
};

export type OfficerLicence = Licence & { user_id: string; holder_name: string; verified_by: string | null };

export type ClientQuestion = {
  id: string;
  about: string | null;
  journal_date: string | null;
  status: "open" | "answered" | "resolved";
  question: string;
  asked_at: string;
  answer: string | null;
  answered_at: string | null;
};

const base = (tenantId: string) => `tenants/${tenantId}/review`;

export const reviewApi = {
  queue: (tenantId: string, status: JournalStatus = "draft") =>
    apiCall<{ status: string; count: number; journals: QueueItem[] }>(
      `${base(tenantId)}/journals?status=${status}`,
    ),
  journal: (tenantId: string, journalId: string) =>
    apiCall<JournalDetail>(`${base(tenantId)}/journals/${journalId}`),
  approve: (tenantId: string, journalId: string, comment: string) =>
    apiCall<{ status: string; journal_no: number | null }>(`${base(tenantId)}/journals/${journalId}/approve`, {
      method: "POST",
      body: { comment: comment.trim() || null },
    }),
  reject: (tenantId: string, journalId: string, reason: string) =>
    apiCall<{ status: string }>(`${base(tenantId)}/journals/${journalId}/reject`, {
      method: "POST",
      body: { reason },
    }),
  askClient: (tenantId: string, journalId: string, message: string) =>
    apiCall<Query>(`${base(tenantId)}/journals/${journalId}/ask-client`, { method: "POST", body: { message } }),
  escalate: (tenantId: string, journalId: string, message: string) =>
    apiCall<Query>(`${base(tenantId)}/journals/${journalId}/escalate`, { method: "POST", body: { message } }),
  resolve: (tenantId: string, queryId: string, response: string) =>
    apiCall<Query>(`${base(tenantId)}/queries/${queryId}/resolve`, { method: "POST", body: { response } }),
  periods: (tenantId: string) => apiCall<{ periods: Period[] }>(`${base(tenantId)}/periods`),
  createPeriod: (tenantId: string, start_date: string, end_date: string) =>
    apiCall<Period>(`${base(tenantId)}/periods`, { method: "POST", body: { start_date, end_date } }),
  accounts: (tenantId: string) => apiCall<{ accounts: Account[] }>(`${base(tenantId)}/accounts`),
  edit: (tenantId: string, journalId: string, reason: string, lines: EditLine[]) =>
    apiCall<{ journal_id: string; replaces_journal_id: string }>(`${base(tenantId)}/journals/${journalId}/edit`, {
      method: "POST",
      body: { reason, lines },
    }),
  myLicences: () => apiCall<{ licences: Licence[] }>("me/reviewer-licences"),
  addLicence: (body: {
    professional_body: string;
    licence_number: string;
    jurisdiction: string;
    valid_from: string;
    valid_until: string | null;
  }) => apiCall<Licence>("me/reviewer-licences", { method: "POST", body }),
};

export const officerApi = {
  list: (status: "pending" | "verified" | "revoked") =>
    apiCall<{ status: string; licences: OfficerLicence[] }>(`platform/reviewer-licences?status=${status}`),
  decide: (licenceId: string, decision: "verify" | "revoke", note: string) =>
    apiCall<OfficerLicence>(`platform/reviewer-licences/${licenceId}/${decision}`, {
      method: "POST",
      body: { note },
    }),
};

export const clientQuestionsApi = {
  list: (tenantId: string, status: "open" | "answered" | "resolved") =>
    apiCall<{ status: string; count: number; questions: ClientQuestion[] }>(
      `tenants/${tenantId}/questions?status=${status}`,
    ),
  answer: (tenantId: string, questionId: string, answer: string) =>
    apiCall<ClientQuestion>(`tenants/${tenantId}/questions/${questionId}/answer`, {
      method: "POST",
      body: { answer },
    }),
};

export type { Result };

export const REVIEW_ROLES = new Set(["reviewer", "second_reviewer"]);

/** Plain-language status labels for the reviewer (UI text stays in English). */
export const STATUS_LABEL: Record<JournalStatus, string> = {
  draft: "Awaiting review",
  posted: "Posted",
  reversed: "Reversed",
  discarded: "Discarded",
};

export const SOURCE_LABEL: Record<string, string> = {
  opening: "Opening balances",
  agent: "AI draft",
  manual: "Manual",
  reversal: "Reversal",
};
