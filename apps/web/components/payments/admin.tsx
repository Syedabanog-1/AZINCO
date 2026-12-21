"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { ProblemAlert, SelectField } from "@/components/kyc/shared";
import { Loading, TextArea } from "@/components/review/parts";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import { type PaymentsOverview, paymentsApi } from "@/lib/payments/api";
import { formatDateTime } from "@/lib/review/format";

/**
 * Back office for payments (Base Standard §5.2; ADR-0027): providers (named here only), FX rates,
 * provider events and the daily settlement reconciliation.
 */
export function PaymentsAdmin() {
  const router = useRouter();
  const [data, setData] = useState<PaymentsOverview | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void paymentsApi.overview().then((res) => {
      if (cancelled) return;
      if (res.ok) setData(res.data);
      else if (res.problem.status === 401) router.replace("/login");
      else setProblem(res.problem);
    });
    return () => {
      cancelled = true;
    };
  }, [router, version]);

  if (!data) return problem ? <ProblemAlert problem={problem} /> : <Loading />;
  return (
    <div className="space-y-8">
      <PageHeader
        title="Payments"
        description="Providers, FX rates, provider events and the daily settlement check. Provider names appear only here, never to clients."
      />
      <Panel title="Providers">
        <table className="w-full text-sm">
          <thead className="text-left text-ink-soft">
            <tr>
              <th className="pb-2 font-medium">Provider</th>
              <th className="pb-2 font-medium">Shown to clients as</th>
              <th className="pb-2 font-medium">Mode</th>
              <th className="pb-2 font-medium">Ready</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line-soft">
            {data.providers.map((p) => (
              <tr key={p.code}>
                <td className="py-2 font-mono">{p.code}</td>
                <td className="py-2">{p.client_label}</td>
                <td className="py-2">{p.sandbox ? <Badge tone="warn">Sandbox</Badge> : <Badge tone="ok">Live</Badge>}</td>
                <td className="py-2">
                  {p.enabled && p.configured ? (
                    <Badge tone="ok">Yes</Badge>
                  ) : (
                    <Badge tone="neutral">{p.enabled ? "Keys not set" : "Disabled"}</Badge>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <SettlementForm providers={data.providers.map((p) => p.code)} onDone={reload} />

      <Panel title="Settlement runs" description="Payments recorded against the provider's report, day by day (Base Standard 5.2).">
        {data.settlements.length === 0 ? <p className="text-sm text-ink-soft">None yet.</p> : null}
        <ul className="space-y-3 text-sm">
          {data.settlements.map((r) => (
            <li key={r.id} className="rounded-md border border-line-soft p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono">{r.provider_code}</span>
                <span>{r.settlement_date}</span>
                <Badge tone={r.status === "clean" ? "ok" : "fail"}>
                  {r.status === "clean" ? "Clean" : `${r.exceptions.length} exception(s)`}
                </Badge>
                <span className="text-ink-soft">
                  {r.matched} matched · {r.report_source} report · {formatDateTime(r.run_at)}
                </span>
              </div>
              {r.exceptions.length ? (
                <ul className="mt-2 list-disc pl-5 text-xs">
                  {r.exceptions.map((e) => (
                    <li key={`${e.provider_ref}-${e.kind}`}>
                      <span className="font-mono">{e.provider_ref}</span> — {e.kind.replaceAll("_", " ")}: {e.detail}
                    </li>
                  ))}
                </ul>
              ) : null}
            </li>
          ))}
        </ul>
      </Panel>

      <Panel title="Provider events" description="Each event is verified by its signature and processed once.">
        <table className="w-full text-sm">
          <thead className="text-left text-ink-soft">
            <tr>
              <th className="pb-2 font-medium">Received</th>
              <th className="pb-2 font-medium">Provider</th>
              <th className="pb-2 font-medium">Event</th>
              <th className="pb-2 font-medium">Result</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line-soft">
            {data.events.map((e) => (
              <tr key={`${e.provider_code}-${e.event_id}`}>
                <td className="py-2">{formatDateTime(e.received_at)}</td>
                <td className="py-2 font-mono">{e.provider_code}</td>
                <td className="py-2 font-mono text-xs">
                  {e.event_type}
                  {e.attempts > 1 ? ` (×${e.attempts})` : ""}
                </td>
                <td className="py-2">
                  <Badge tone={e.status === "processed" ? "ok" : e.status === "exception" ? "fail" : "neutral"}>{e.status}</Badge>
                  {e.reason ? <span className="block text-xs text-ink-soft">{e.reason}</span> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <Panel title="FX rates" description="PKR per unit (ADR-0009). Payments use the latest rate on or before their day.">
        {data.fx_rates.some((r) => r.source === "SANDBOX") ? (
          <Alert kind="info">SANDBOX rates are synthetic and are refused in production.</Alert>
        ) : null}
        <table className="mt-3 w-full text-sm">
          <tbody className="divide-y divide-line-soft">
            {data.fx_rates.map((r) => (
              <tr key={`${r.rate_date}-${r.currency}-${r.source}`}>
                <td className="py-1.5">{r.rate_date}</td>
                <td className="py-1.5">{r.currency}</td>
                <td className="py-1.5 font-mono">{r.pkr_per_unit}</td>
                <td className="py-1.5">{r.source}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </div>
  );
}

function SettlementForm({ providers, onDone }: { providers: string[]; onDone: () => void }) {
  const [provider, setProvider] = useState(providers[0] ?? "");
  const [day, setDay] = useState(new Date().toISOString().slice(0, 10));
  const [csv, setCsv] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function run(e: FormEvent) {
    e.preventDefault();
    setProblem(null);
    const res = await paymentsApi.settle({ provider_code: provider, settlement_date: day, report_csv: csv.trim() || null });
    if (res.ok) {
      setNotice(`Reconciled: ${res.data.matched} matched, ${res.data.exceptions.length} exception(s).`);
      onDone();
    } else setProblem(res.problem);
  }

  return (
    <Panel title="Reconcile a day" description="Upload the provider's settlement report (CSV: provider_ref, amount, currency). The sandbox Banking Channels provider supplies its own.">
      <form onSubmit={run} className="space-y-3">
        <div className="grid gap-4 sm:grid-cols-2">
          <SelectField label="Provider" value={provider} onChange={(e) => setProvider(e.target.value)}>
            {providers.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </SelectField>
          <Field label="Settlement date" type="date" value={day} onChange={(e) => setDay(e.target.value)} />
        </div>
        <TextArea label="Settlement report CSV (optional for the sandbox provider)" value={csv} onChange={(e) => setCsv(e.target.value)} />
        {notice ? <Alert kind="success">{notice}</Alert> : null}
        <ProblemAlert problem={problem} />
        <Button type="submit">Reconcile</Button>
      </form>
    </Panel>
  );
}
