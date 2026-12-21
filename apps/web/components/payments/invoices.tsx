"use client";

import { useEffect, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { ProblemAlert } from "@/components/kyc/shared";
import { Badge, Button, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import {
  type Checkout,
  type Invoice,
  isOverdue,
  KIND_LABEL,
  type PayMethod,
  paymentsApi,
  safeRedirect,
} from "@/lib/payments/api";
import { formatDate } from "@/lib/review/format";
import { formatMoney } from "@/lib/tasks/api";

/**
 * A task's invoices and how to pay them (Base Standard §5.1, §5.2; ADR-0027). The client chooses
 * "Banking Channels" or "Card"; the payment is confirmed only by the provider's signed message.
 */
export function InvoicesPanel({
  tenantId,
  invoices,
  canPay,
  staff,
  disclosure,
  onPaid,
}: {
  tenantId: string;
  invoices: Invoice[];
  canPay: boolean;
  staff: boolean;
  disclosure: string | null;
  onPaid: () => void;
}) {
  const [methods, setMethods] = useState<PayMethod[]>([]);
  const [checkout, setCheckout] = useState<Checkout | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const open = invoices.filter((i) => i.status === "issued");

  useEffect(() => {
    if (!canPay || open.length === 0) return;
    let cancelled = false;
    void paymentsApi.invoices(tenantId).then((res) => {
      if (!cancelled && res.ok) setMethods(res.data.methods);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, canPay, open.length]);

  if (invoices.length === 0) return null;

  async function pay(inv: Invoice, method: PayMethod["method"]) {
    setBusy(true);
    setProblem(null);
    const res = await paymentsApi.checkout(tenantId, inv.id, method);
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    const target = safeRedirect(res.data.redirect_url);
    if (target) {
      window.location.assign(target);
      return;
    }
    setCheckout(res.data);
  }

  async function completeSandbox() {
    if (!checkout) return;
    setBusy(true);
    const res = await paymentsApi.sandboxComplete(tenantId, checkout.checkout_id);
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    setCheckout(null);
    onPaid();
  }

  return (
    <Panel
      title="Invoices and payment"
      description="Work starts after the advance is received; final deliverables are released only after the balance is paid (Base Standard 5.1)."
    >
      {disclosure && open.some((i) => i.kind === "advance") ? (
        <p className="mb-4 rounded-md bg-paper px-3 py-2 text-sm text-ink-soft">
          <span className="font-semibold text-ink">About your advance:</span> {disclosure}
        </p>
      ) : null}
      <table className="w-full text-sm">
        <thead className="text-left text-ink-soft">
          <tr>
            <th className="pb-2 font-medium">Invoice</th>
            <th className="pb-2 font-medium">For</th>
            <th className="pb-2 text-right font-medium">Amount</th>
            <th className="pb-2 pl-6 font-medium">Due</th>
            <th className="pb-2 font-medium">Status</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line-soft">
          {invoices.map((inv) => (
            <tr key={inv.id} className="align-top">
              <td className="py-2.5 font-mono">{inv.number}</td>
              <td className="py-2.5">{KIND_LABEL[inv.kind]}</td>
              <td className="py-2.5 text-right font-mono">
                {formatMoney(inv.amount, inv.currency)}
                {staff && inv.payment ? (
                  <span className="block font-sans text-xs text-ink-soft">
                    USD {inv.payment.amount_usd} · PKR {inv.payment.amount_pkr}
                    <br />
                    rate {inv.payment.fx_rate_usd} ({inv.payment.fx_source}
                    {inv.payment.fx_rate_date ? `, ${inv.payment.fx_rate_date}` : ""})
                  </span>
                ) : null}
              </td>
              <td className="py-2.5 pl-6">{formatDate(inv.due_at)}</td>
              <td className="py-2.5">
                {inv.status === "paid" ? (
                  <Badge tone="ok" dot>
                    Paid {inv.paid_at ? formatDate(inv.paid_at) : ""}
                  </Badge>
                ) : inv.status === "void" ? (
                  <Badge>Void</Badge>
                ) : isOverdue(inv) ? (
                  <Badge tone="fail" dot>
                    Overdue
                  </Badge>
                ) : (
                  <Badge tone="warn" dot>
                    Open
                  </Badge>
                )}
                {inv.paid_with ? <span className="block text-xs text-ink-soft">{inv.paid_with}</span> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {canPay && open.length > 0 && !checkout ? (
        <div className="mt-4 space-y-2 border-t border-line-soft pt-4">
          {open.map((inv) => (
            <div key={inv.id} className="flex flex-wrap items-center gap-2">
              <span className="text-sm">
                Pay {inv.number} ({formatMoney(inv.amount, inv.currency)}) with:
              </span>
              {methods.map((m) => (
                <Button
                  key={m.method}
                  size="sm"
                  variant={m.method === "banking_channels" ? "primary" : "secondary"}
                  disabled={!m.available || busy}
                  title={m.available ? undefined : "Not available yet"}
                  onClick={() => void pay(inv, m.method)}
                >
                  {m.label}
                  {m.available ? "" : " (not available)"}
                </Button>
              ))}
            </div>
          ))}
        </div>
      ) : null}

      {checkout ? (
        <div className="mt-4 space-y-3 border-t border-line-soft pt-4">
          <Alert kind="info">
            {checkout.label}: {checkout.instructions}
          </Alert>
          {checkout.sandbox ? (
            <div className="flex flex-wrap gap-2">
              <Button size="sm" disabled={busy} onClick={() => void completeSandbox()}>
                {busy ? "Confirming…" : "Complete sandbox payment"}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setCheckout(null)}>
                Cancel
              </Button>
            </div>
          ) : null}
        </div>
      ) : null}
      <ProblemAlert problem={problem} />
    </Panel>
  );
}
