"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ProblemAlert } from "@/components/kyc/shared";
import { Empty, Loading } from "@/components/review/parts";
import { Badge, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, type Problem } from "@/lib/auth/client";
import { type Invoice, isOverdue, KIND_LABEL, paymentsApi } from "@/lib/payments/api";
import { formatDate } from "@/lib/review/format";
import { formatMoney } from "@/lib/tasks/api";

/** All of the client's invoices; each is paid from its task (Base Standard 5.1). */
export function ClientInvoices() {
  const router = useRouter();
  const [invoices, setInvoices] = useState<Invoice[] | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [none, setNone] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then(async (me) => {
      if (cancelled) return;
      if (!me.ok) {
        if (me.problem.status === 401) router.replace("/login");
        return;
      }
      const tid = me.data.memberships.find((m) => m.permissions.includes("invoice:read"))?.tenant_id;
      if (!tid) return setNone(true);
      const res = await paymentsApi.invoices(tid);
      if (cancelled) return;
      if (res.ok) setInvoices(res.data.invoices);
      else setProblem(res.problem);
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  if (none) return <Empty title="No invoices">Invoices appear here once a quote is accepted.</Empty>;
  if (!invoices && !problem) return <Loading />;
  return (
    <div className="space-y-8">
      <PageHeader
        title="Invoices"
        description="Advance, balance and full-fee invoices for your tasks. Pay an invoice from its task page by Banking Channels or card."
      />
      <ProblemAlert problem={problem} />
      {invoices && invoices.length === 0 ? <Empty title="No invoices yet" /> : null}
      {invoices && invoices.length > 0 ? (
        <Panel>
          <table className="w-full text-sm">
            <thead className="text-left text-ink-soft">
              <tr>
                <th className="pb-2 font-medium">Invoice</th>
                <th className="pb-2 font-medium">Task</th>
                <th className="pb-2 font-medium">For</th>
                <th className="pb-2 text-right font-medium">Amount</th>
                <th className="pb-2 pl-6 font-medium">Due</th>
                <th className="pb-2 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line-soft">
              {invoices.map((inv) => (
                <tr key={inv.id}>
                  <td className="py-2.5 font-mono">{inv.number}</td>
                  <td className="py-2.5">
                    <Link href={`/tasks/${inv.task_id}`} className="text-brand hover:underline">
                      {inv.task_title}
                    </Link>
                  </td>
                  <td className="py-2.5">{KIND_LABEL[inv.kind]}</td>
                  <td className="py-2.5 text-right font-mono">{formatMoney(inv.amount, inv.currency)}</td>
                  <td className="py-2.5 pl-6">{formatDate(inv.due_at)}</td>
                  <td className="py-2.5">
                    {inv.status === "paid" ? (
                      <Badge tone="ok">Paid</Badge>
                    ) : inv.status === "void" ? (
                      <Badge>Void</Badge>
                    ) : isOverdue(inv) ? (
                      <Badge tone="fail">Overdue</Badge>
                    ) : (
                      <Badge tone="warn">Open</Badge>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
      ) : null}
    </div>
  );
}
