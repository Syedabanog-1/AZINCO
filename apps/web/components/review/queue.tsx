"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { Badge, Button, ButtonLink, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, messageFor } from "@/lib/auth/client";
import { type JournalStatus, type Period, type QueueItem, reviewApi, SOURCE_LABEL } from "@/lib/review/api";
import { formatDate } from "@/lib/review/format";
import { Amount, BackLink, Empty, Loading, StatusBadge } from "./parts";

const TABS: { status: JournalStatus; label: string }[] = [
  { status: "draft", label: "Awaiting review" },
  { status: "posted", label: "Posted" },
  { status: "discarded", label: "Discarded" },
];

export function ReviewQueue({ tenantId }: { tenantId: string }) {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [tab, setTab] = useState<JournalStatus>("draft");
  const [items, setItems] = useState<QueueItem[] | null>(null);
  const [periods, setPeriods] = useState<Period[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(async () => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((r) => {
      if (!cancelled && r.ok) setMe(r.data);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([reviewApi.queue(tenantId, tab), reviewApi.periods(tenantId)]).then(([q, p]) => {
      if (cancelled) return;
      if (q.ok) setItems(q.data.journals);
      else if (q.problem.status === 401) router.replace("/login");
      else setError(messageFor(q.problem));
      if (p.ok) setPeriods(p.data.periods);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, tab, router, version]);

  const workspace = me?.memberships.find((m) => m.tenant_id === tenantId);

  return (
    <div className="space-y-8">
      <div className="space-y-4">
        <BackLink href="/review">All workspaces</BackLink>
        <PageHeader
          title={workspace?.tenant_name ?? "Review queue"}
          description="Drafts are listed oldest first. Open an item to see its evidence and decide."
          actions={
            <>
              <ButtonLink href={`/review/${tenantId}/tasks`} variant="secondary">
                Tasks
              </ButtonLink>
              <ButtonLink href={`/review/${tenantId}/acceptance`} variant="secondary">
                Client acceptance (KYC)
              </ButtonLink>
            </>
          }
        />
      </div>

      {error ? <Alert kind="error">{error}</Alert> : null}

      <div role="tablist" aria-label="Journal status" className="flex gap-2">
        {TABS.map((t) => (
          <button
            key={t.status}
            role="tab"
            aria-selected={tab === t.status}
            onClick={() => {
              if (t.status === tab) return;
              setItems(null);
              setTab(t.status);
            }}
            className={`rounded-full px-3.5 py-1.5 text-sm font-medium ${
              tab === t.status ? "bg-brand text-white" : "bg-surface text-ink-soft ring-1 ring-line hover:text-ink"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {items === null ? (
        <Loading />
      ) : items.length === 0 ? (
        <Empty title={tab === "draft" ? "Nothing awaiting review" : "No journals here yet"}>
          {tab === "draft" ? "New drafts appear here as soon as they are prepared." : null}
        </Empty>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-line bg-surface">
          <table className="figures w-full text-sm">
            <caption className="sr-only">Journals: {tab}</caption>
            <thead>
              <tr className="border-b border-line text-left text-ink-faint">
                <th scope="col" className="px-4 py-3 font-medium">Date</th>
                <th scope="col" className="px-4 py-3 font-medium">Description</th>
                <th scope="col" className="px-4 py-3 font-medium">Source</th>
                <th scope="col" className="px-4 py-3 text-right font-medium">Lines</th>
                <th scope="col" className="px-4 py-3 text-right font-medium">Total</th>
                <th scope="col" className="px-4 py-3 font-medium">Status</th>
              </tr>
            </thead>
            <tbody>
              {items.map((j) => (
                <tr key={j.id} className="border-b border-line-soft last:border-0 hover:bg-paper">
                  <td className="px-4 py-3 whitespace-nowrap">{formatDate(j.journal_date)}</td>
                  <td className="px-4 py-3">
                    <Link href={`/review/${tenantId}/journals/${j.id}`} className="font-medium text-brand hover:underline">
                      {j.description}
                    </Link>
                    {j.open_queries > 0 ? (
                      <span className="ml-2">
                        <Badge tone="warn">{j.open_queries} open question{j.open_queries > 1 ? "s" : ""}</Badge>
                      </span>
                    ) : null}
                  </td>
                  <td className="px-4 py-3 whitespace-nowrap text-ink-soft">{SOURCE_LABEL[j.source] ?? j.source}</td>
                  <td className="px-4 py-3 text-right">{j.line_count}</td>
                  <td className="px-4 py-3 text-right">
                    <Amount value={j.total} />
                  </td>
                  <td className="px-4 py-3 whitespace-nowrap">
                    <StatusBadge status={j.status} />
                    {j.journal_no ? <span className="ml-2 text-xs text-ink-faint">No. {j.journal_no}</span> : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <PeriodsPanel tenantId={tenantId} periods={periods} onCreated={reload} />
    </div>
  );
}

function PeriodsPanel({
  tenantId,
  periods,
  onCreated,
}: {
  tenantId: string;
  periods: Period[] | null;
  onCreated: () => Promise<void>;
}) {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "error" | "success"; text: string } | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    const res = await reviewApi.createPeriod(tenantId, start, end);
    setBusy(false);
    if (res.ok) {
      setMessage({ kind: "success", text: "The accounting period is open." });
      setStart("");
      setEnd("");
      await onCreated();
    } else setMessage({ kind: "error", text: messageFor(res.problem) });
  }

  return (
    <Panel
      title="Accounting periods"
      description="A journal can be posted only into an open period that covers its date. Opening a period needs a verified MFA session."
    >
      {periods && periods.length > 0 ? (
        <ul className="mb-5 divide-y divide-line-soft text-sm">
          {periods.map((p) => (
            <li key={p.id} className="flex items-center justify-between py-2">
              <span>
                {formatDate(p.start_date)} &ndash; {formatDate(p.end_date)}
              </span>
              <Badge tone={p.status === "locked" ? "neutral" : "ok"}>{p.status}</Badge>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mb-5 text-sm text-ink-soft">No periods yet.</p>
      )}
      {message ? <Alert kind={message.kind}>{message.text}</Alert> : null}
      <form onSubmit={submit} className="mt-3 grid gap-4 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
        <Field label="Starts" name="start" type="date" required value={start} onChange={(e) => setStart(e.target.value)} />
        <Field label="Ends" name="end" type="date" required value={end} onChange={(e) => setEnd(e.target.value)} />
        <Button type="submit" disabled={busy} variant="secondary">
          {busy ? "Opening..." : "Open period"}
        </Button>
      </form>
    </Panel>
  );
}
