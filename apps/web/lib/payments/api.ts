// Typed calls to the payments API (Step 1.6 [SANDBOX], ADR-0027). The client sees only
// "Banking Channels" and "Card (processed by Stripe)"; provider codes stay in the admin console.
import { apiCall } from "@/lib/auth/client";

export type Invoice = {
  id: string;
  task_id: string;
  task_title: string;
  number: string;
  kind: "advance" | "balance" | "full";
  status: "issued" | "paid" | "void";
  currency: string;
  amount: string;
  issued_at: string;
  due_at: string;
  paid_at: string | null;
  paid_with: string | null;
  payment?: {
    amount_usd: string;
    amount_pkr: string;
    fx_rate_usd: string;
    fx_rate_pkr: string;
    fx_rate_date: string | null;
    fx_source: string;
  };
};

export type PayMethod = {
  method: "banking_channels" | "card";
  label: string;
  available: boolean;
  sandbox: boolean;
};

export type Checkout = {
  checkout_id: string;
  method: PayMethod["method"];
  label: string;
  redirect_url: string | null;
  instructions: string;
  sandbox: boolean;
};

export const KIND_LABEL: Record<Invoice["kind"], string> = {
  advance: "Advance",
  balance: "Balance",
  full: "Full fee",
};

export type Settlement = {
  id: string;
  provider_code: string;
  settlement_date: string;
  report_source: "provider" | "upload" | "mock";
  matched: number;
  exceptions: { provider_ref: string; kind: string; detail: string }[];
  status: "clean" | "exceptions";
  run_at: string;
};

export type PaymentsOverview = {
  providers: {
    code: string;
    segment: string;
    display_group: string;
    client_label: string;
    enabled: boolean;
    sandbox: boolean;
    configured: boolean;
  }[];
  events: {
    provider_code: string;
    event_id: string;
    event_type: string;
    status: "received" | "processed" | "ignored" | "exception";
    reason: string | null;
    attempts: number;
    received_at: string;
  }[];
  settlements: Settlement[];
  fx_rates: { rate_date: string; currency: string; pkr_per_unit: string; source: string }[];
};

/** Is the invoice past its due date and still open? */
export function isOverdue(inv: Invoice, now: Date = new Date()): boolean {
  return inv.status === "issued" && new Date(inv.due_at).getTime() < now.getTime();
}

/** Only a provider's own https page may be opened from a checkout. */
export function safeRedirect(url: string | null): string | null {
  if (!url) return null;
  try {
    const u = new URL(url);
    return u.protocol === "https:" ? u.toString() : null;
  } catch {
    return null;
  }
}

export const paymentsApi = {
  invoices: (tenantId: string) =>
    apiCall<{ invoices: Invoice[]; methods: PayMethod[] }>(`tenants/${tenantId}/invoices`),
  checkout: (tenantId: string, invoiceId: string, method: PayMethod["method"]) =>
    apiCall<Checkout>(`tenants/${tenantId}/invoices/${invoiceId}/checkout`, { method: "POST", body: { method } }),
  sandboxComplete: (tenantId: string, checkoutId: string) =>
    apiCall<{ status: string; payment_id?: string }>(`tenants/${tenantId}/checkouts/${checkoutId}/sandbox-complete`, {
      method: "POST",
    }),
  overview: () => apiCall<PaymentsOverview>("platform/payments"),
  settle: (body: { provider_code: string; settlement_date: string; report_csv: string | null }) =>
    apiCall<Settlement>("platform/payments/settlements", { method: "POST", body }),
};
