"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { ProblemAlert, SelectField } from "@/components/kyc/shared";
import { BackLink, Empty, Loading, TextArea } from "@/components/review/parts";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, type Problem } from "@/lib/auth/client";
import { InvoicesPanel } from "@/components/payments/invoices";
import { uploadDocument } from "@/lib/documents/upload";
import {
  type ChecklistItem,
  formatMoney,
  type Move,
  type Quote,
  type QuoteForm,
  type QuotePreview,
  quoteBody,
  quoteProblems,
  STAGES,
  STATE_TONE,
  stageIndex,
  type TaskDetail,
  tasksApi,
  type Viewer,
} from "@/lib/tasks/api";
import { formatDate, formatDateTime } from "@/lib/review/format";

const SERVICE_LABEL: Record<string, string> = {
  bookkeeping: "Bookkeeping",
  bank_reconciliation: "Bank reconciliation",
  management_reports: "Management reports",
  financial_statements: "Financial statements",
  payroll_records: "Payroll records",
  sales_tax_records: "Sales tax, VAT or GST records",
  income_tax_records: "Income tax records",
};

/**
 * One task as its client, its reviewer or a platform administrator sees it (Base Standard §4.2,
 * §4.3, §9.2, §9.4, §9.5; ADR-0026). The buttons shown are the moves the API says this person may
 * make; the database checks every one again.
 */
export function TaskDetailView({
  tenantId,
  taskId,
  viewer,
  backHref,
}: {
  tenantId: string;
  taskId: string;
  viewer: Viewer;
  backHref: string;
}) {
  const router = useRouter();
  const [d, setD] = useState<TaskDetail | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((res) => {
      if (cancelled) return;
      if (res.ok) setMe(res.data);
      else if (res.problem.status === 401) router.replace("/login");
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    let cancelled = false;
    void tasksApi.get(tenantId, taskId, viewer).then((res) => {
      if (cancelled) return;
      if (res.ok) setD(res.data);
      else setProblem(res.problem);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, taskId, viewer]);

  if (!d) return problem ? <ProblemAlert problem={problem} /> : <Loading />;
  const perms = me?.memberships.find((m) => m.tenant_id === tenantId)?.permissions ?? [];
  const can = {
    sign: perms.includes("engagement:sign"),
    upload: perms.includes("document:upload"),
    edit: perms.includes("task:create"),
    pay: perms.includes("payment:make"),
    raise: perms.includes("task:create") || perms.includes("review:decide") || viewer === "admin",
  };
  const done = (next: TaskDetail, message: string) => {
    setD(next);
    setNotice(message);
    setProblem(null);
  };
  const t = d.task;
  const stage = stageIndex(t.state);

  return (
    <div className="space-y-8">
      <BackLink href={backHref}>All tasks</BackLink>
      <PageHeader
        title={t.title}
        description={`${d.client ? `${d.client.name} · ` : ""}${formatDate(t.period_start)} to ${formatDate(t.period_end)} · ${t.payment_model_title}`}
        status={
          <span className="flex flex-wrap items-center gap-2">
            <Badge tone={STATE_TONE[t.state]} dot>
              {t.state_label}
            </Badge>
            {t.priority === "rush" ? <Badge tone="warn">Rush</Badge> : null}
            {t.clock.paused ? <Badge tone="warn">Clock paused</Badge> : null}
          </span>
        }
      />
      {notice ? <Alert kind="success">{notice}</Alert> : null}
      <ProblemAlert problem={problem} />

      <Panel title="Progress">
        <ol className="grid gap-2 sm:grid-cols-5">
          {STAGES.map((s, i) => (
            <li
              key={s.label}
              className={`rounded-md border px-3 py-2 text-sm ${i === stage ? "border-brand bg-brand-tint font-semibold text-brand" : i < stage ? "border-line text-ink-soft" : "border-line-soft text-ink-faint"}`}
            >
              <span className="block text-xs">Stage {i + 1}</span>
              {s.label}
            </li>
          ))}
        </ol>
        {t.state === "in_escrow" && d.escrow_disclosure ? (
          <p className="mt-3 text-xs text-ink-soft">
            <span className="font-semibold">In Escrow (Work Active):</span> {d.escrow_disclosure}
          </p>
        ) : null}
        {t.clock.paused && t.clock.response_due_at ? (
          <p className="mt-3 text-sm text-warn">
            Waiting for information from the client. Please answer by {formatDateTime(t.clock.response_due_at)}; the
            turnaround time is paused until then.
          </p>
        ) : null}
        {t.state_reason ? <p className="mt-3 text-sm text-ink-soft">Last note: {t.state_reason}</p> : null}
        {t.approved_by_name ? (
          <p className="mt-2 text-sm">
            Work approved by {t.approved_by_name}
            {t.approved_at ? `, ${formatDateTime(t.approved_at)}` : ""}.
          </p>
        ) : null}
      </Panel>

      <Moves
        d={d}
        onMove={async (m, reason) => {
          const res = await tasksApi.move(tenantId, taskId, viewer, m.to_state, reason);
          if (res.ok) done(res.data, `Task moved to ${m.to_label}.`);
          else setProblem(res.problem);
        }}
      />

      {d.can.edit_scope && can.edit && viewer !== "admin" ? (
        <ScopePanel d={d} tenantId={tenantId} onSaved={(n) => done(n, "Scope saved. Any open quote was replaced; AZINCO will issue a new one.")} />
      ) : (
        <Panel title="Scope">
          <p className="text-sm">{t.services.map((s) => SERVICE_LABEL[s] ?? s).join(" · ")}</p>
          {t.deadline ? <p className="mt-1 text-sm text-ink-soft">Deadline {formatDate(t.deadline)}</p> : null}
        </Panel>
      )}

      <QuotesPanel
        d={d}
        tenantId={tenantId}
        viewer={viewer}
        canSign={can.sign && viewer !== "admin"}
        onDone={done}
        onProblem={setProblem}
      />

      <InvoicesPanel
        tenantId={tenantId}
        invoices={d.invoices}
        canPay={can.pay && viewer === "client"}
        staff={viewer !== "client"}
        disclosure={d.escrow_disclosure}
        onPaid={async () => {
          const res = await tasksApi.get(tenantId, taskId, viewer);
          if (res.ok) done(res.data, "Payment received. Thank you.");
        }}
      />

      <ChecklistPanel
        d={d}
        tenantId={tenantId}
        canUpload={can.upload && viewer !== "admin"}
        onDone={done}
        onProblem={setProblem}
      />

      <ChangesPanel
        d={d}
        tenantId={tenantId}
        canRaise={can.raise && viewer !== "admin"}
        onDone={done}
        onProblem={setProblem}
      />

      <Panel title="History" description="Every change of state, by whom and why (Base Standard 4.3).">
        <ol className="space-y-2 text-sm">
          {d.history.map((h, i) => (
            <li key={`${h.at}-${i}`} className="flex flex-wrap gap-x-3">
              <span className="w-40 text-ink-soft">{formatDateTime(h.at)}</span>
              <Badge tone={STATE_TONE[h.to_state]}>{h.to_label}</Badge>
              <span>{h.by ?? "System"}</span>
              {h.reason ? <span className="text-ink-soft">— {h.reason}</span> : null}
            </li>
          ))}
        </ol>
      </Panel>
    </div>
  );
}

function Moves({ d, onMove }: { d: TaskDetail; onMove: (m: Move, reason: string | null) => Promise<void> }) {
  const [open, setOpen] = useState<Move | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  if (d.moves.length === 0 && d.waiting_for.length === 0) return null;

  async function go(m: Move, why: string | null) {
    setBusy(true);
    await onMove(m, why);
    setBusy(false);
    setOpen(null);
    setReason("");
  }

  return (
    <Panel title="Next steps">
      {d.waiting_for.length > 0 ? (
        <ul className="mb-4 space-y-1 text-sm text-ink-soft">
          {d.waiting_for.map((m) => (
            <li key={m.to_state}>
              <span className="font-medium text-ink">{m.to_label}</span>: {m.note ?? `${m.label}.`}
            </li>
          ))}
        </ul>
      ) : null}
      <div className="flex flex-wrap gap-2">
        {d.moves.map((m) => (
          <Button
            key={m.to_state}
            variant={m.to_state === "cancelled" || m.to_state === "disputed" ? "secondary" : "primary"}
            size="sm"
            disabled={busy}
            onClick={() => (m.reason_required ? setOpen(m) : void go(m, null))}
          >
            {m.label}
          </Button>
        ))}
      </div>
      {open ? (
        <form
          className="mt-4 space-y-3 rounded-md border border-line-soft p-4"
          onSubmit={(e) => {
            e.preventDefault();
            void go(open, reason.trim());
          }}
        >
          <TextArea
            label={`${open.label}: reason`}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            minLength={10}
            maxLength={2000}
            required
          />
          <div className="flex gap-2">
            <Button type="submit" size="sm" disabled={busy || reason.trim().length < 10}>
              {open.label}
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setOpen(null)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : null}
    </Panel>
  );
}

function ScopePanel({ d, tenantId, onSaved }: { d: TaskDetail; tenantId: string; onSaved: (n: TaskDetail) => void }) {
  const t = d.task;
  const [title, setTitle] = useState(t.title);
  const [start, setStart] = useState(t.period_start);
  const [end, setEnd] = useState(t.period_end);
  const [deadline, setDeadline] = useState(t.deadline ?? "");
  const [priority, setPriority] = useState(t.priority);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    const res = await tasksApi.update(tenantId, t.id, {
      title,
      services: t.services,
      period_start: start,
      period_end: end,
      deadline: deadline || null,
      priority,
    });
    if (res.ok) onSaved(res.data);
    else setProblem(res.problem);
  }

  return (
    <Panel title="Scope" description="You can change the scope while the task is a draft. The services fix the document checklist.">
      <form onSubmit={save} className="space-y-4">
        <p className="text-sm">{t.services.map((s) => SERVICE_LABEL[s] ?? s).join(" · ")}</p>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Title" value={title} onChange={(e) => setTitle(e.target.value)} />
          <Field label="Period from" type="date" value={start} onChange={(e) => setStart(e.target.value)} />
          <Field label="Period to" type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
          <Field label="Deadline (optional)" type="date" value={deadline} onChange={(e) => setDeadline(e.target.value)} />
        </div>
        <SelectField label="Priority" value={priority} onChange={(e) => setPriority(e.target.value as "normal" | "rush")}>
          <option value="normal">Normal</option>
          <option value="rush">Rush (a rush fee may apply)</option>
        </SelectField>
        <ProblemAlert problem={problem} />
        <Button type="submit" size="sm" variant="secondary">
          Save scope
        </Button>
      </form>
    </Panel>
  );
}

function QuoteCard({ q, children }: { q: Quote; children?: ReactNode }) {
  const tone = { issued: "brand", accepted: "ok", declined: "fail", superseded: "neutral", withdrawn: "neutral" } as const;
  return (
    <div className="rounded-md border border-line p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-sans text-sm font-semibold tracking-normal">
          {q.change_request_id ? "Change quote" : "Quote"} {q.version} · {q.pricing_model_title}
        </h3>
        <Badge tone={tone[q.status]}>{q.status === "issued" ? (q.expired ? "Expired" : "Open") : q.status}</Badge>
      </div>
      <table className="mt-3 w-full text-sm">
        <thead className="text-left text-ink-soft">
          <tr>
            <th className="pb-1 font-medium">Item</th>
            <th className="pb-1 text-right font-medium">Quantity</th>
            <th className="pb-1 text-right font-medium">Unit price</th>
            <th className="pb-1 text-right font-medium">Amount</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line-soft">
          {q.lines.map((l, i) => (
            <tr key={i}>
              <td className="py-1.5">{l.description}</td>
              <td className="py-1.5 text-right font-mono">{l.quantity}</td>
              <td className="py-1.5 text-right font-mono">{l.unit_price}</td>
              <td className="py-1.5 text-right font-mono">{formatMoney(l.amount, q.currency)}</td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr className="font-semibold">
            <td className="pt-2" colSpan={3}>
              Total
            </td>
            <td className="pt-2 text-right font-mono">{formatMoney(q.subtotal, q.currency)}</td>
          </tr>
          {q.advance_amount ? (
            <tr>
              <td className="text-ink-soft" colSpan={3}>
                Advance before work starts ({q.advance_percent}%)
              </td>
              <td className="text-right font-mono">{formatMoney(q.advance_amount, q.currency)}</td>
            </tr>
          ) : null}
        </tfoot>
      </table>
      <dl className="mt-3 grid gap-2 text-sm sm:grid-cols-2">
        <div>
          <dt className="text-ink-soft">Included</dt>
          <dd>{q.includes}</dd>
        </div>
        <div>
          <dt className="text-ink-soft">A new quote is needed if</dt>
          <dd>{q.requote_triggers}</dd>
        </div>
      </dl>
      <p className="mt-2 text-xs text-ink-soft">
        Issued {formatDateTime(q.issued_at)}
        {q.issued_by_name ? ` by ${q.issued_by_name}` : ""} · valid until {formatDate(q.valid_until)}
        {q.decided_at ? ` · ${q.status} ${formatDateTime(q.decided_at)}${q.decided_by_name ? ` by ${q.decided_by_name}` : ""}` : ""}
      </p>
      {children}
    </div>
  );
}

function QuotesPanel({
  d,
  tenantId,
  viewer,
  canSign,
  onDone,
  onProblem,
}: {
  d: TaskDetail;
  tenantId: string;
  viewer: Viewer;
  canSign: boolean;
  onDone: (n: TaskDetail, m: string) => void;
  onProblem: (p: Problem | null) => void;
}) {
  const [declining, setDeclining] = useState<string | null>(null);
  const [why, setWhy] = useState("");
  const shown = d.quotes.filter((q) => viewer === "admin" || q.status !== "superseded");
  const openChange = d.change_requests.filter((c) => c.status === "open" || c.status === "quoted");
  return (
    <Panel
      title="Quotes"
      description="Base Standard 9.2: each quote states the pricing model, what is included and what triggers a re-quote. Amounts are calculated by the platform."
    >
      {shown.length === 0 ? <p className="text-sm text-ink-soft">No quote yet. AZINCO prepares it from the scope and the checklist.</p> : null}
      <div className="space-y-4">
        {shown.map((q) => (
          <QuoteCard key={q.id} q={q}>
            {q.status === "issued" && !q.expired && canSign ? (
              <div className="mt-4 flex flex-wrap gap-2 border-t border-line-soft pt-3">
                <Button
                  size="sm"
                  onClick={async () => {
                    const res = await tasksApi.acceptQuote(tenantId, d.task.id, q.id, q.quote_sha256);
                    if (res.ok) onDone(res.data, "Quote accepted.");
                    else onProblem(res.problem);
                  }}
                >
                  Accept quote
                </Button>
                <Button size="sm" variant="secondary" onClick={() => setDeclining(q.id)}>
                  Decline
                </Button>
              </div>
            ) : null}
            {declining === q.id ? (
              <form
                className="mt-3 space-y-2"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const res = await tasksApi.declineQuote(tenantId, d.task.id, q.id, why.trim());
                  if (res.ok) onDone(res.data, "Quote declined.");
                  else onProblem(res.problem);
                  setDeclining(null);
                }}
              >
                <TextArea label="Why do you decline it?" value={why} onChange={(e) => setWhy(e.target.value)} minLength={5} required />
                <Button type="submit" size="sm" variant="secondary" disabled={why.trim().length < 5}>
                  Decline the quote
                </Button>
              </form>
            ) : null}
            {q.status === "issued" && viewer === "admin" ? (
              <div className="mt-3 border-t border-line-soft pt-3">
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={async () => {
                    const res = await tasksApi.withdrawQuote(tenantId, d.task.id, q.id);
                    if (res.ok) onDone(res.data, "Quote withdrawn.");
                    else onProblem(res.problem);
                  }}
                >
                  Withdraw quote
                </Button>
              </div>
            ) : null}
          </QuoteCard>
        ))}
      </div>
      {viewer === "admin" && (d.task.state === "draft" || openChange.length > 0) ? (
        <QuoteFormPanel d={d} tenantId={tenantId} openChange={openChange} onDone={onDone} />
      ) : null}
    </Panel>
  );
}

function emptyQuote(): QuoteForm {
  const until = new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 10);
  return {
    pricing_model: "per_document",
    lines: [{ description: "", quantity: "1", unit_price: "" }],
    document_count: "0",
    bank_accounts: "0",
    entities: "1",
    backlog_months: "0",
    foreign_currency: false,
    payroll: false,
    inventory: false,
    rush: false,
    includes: "",
    requote_triggers: "",
    valid_until: until,
    change_request_id: null,
  };
}

function QuoteFormPanel({
  d,
  tenantId,
  openChange,
  onDone,
}: {
  d: TaskDetail;
  tenantId: string;
  openChange: TaskDetail["change_requests"];
  onDone: (n: TaskDetail, m: string) => void;
}) {
  const [q, setQ] = useState<QuoteForm>(() => ({
    ...emptyQuote(),
    rush: d.task.priority === "rush",
    change_request_id: d.task.state === "draft" ? null : (openChange[0]?.id ?? null),
  }));
  const [preview, setPreview] = useState<QuotePreview | null>(null);
  const [hints, setHints] = useState<string[]>([]);
  const [problem, setProblem] = useState<Problem | null>(null);

  function set<K extends keyof QuoteForm>(k: K, v: QuoteForm[K]) {
    setQ((o) => ({ ...o, [k]: v }));
    setPreview(null);
  }
  function setLine(i: number, k: "description" | "quantity" | "unit_price", v: string) {
    setQ((o) => ({ ...o, lines: o.lines.map((l, j) => (j === i ? { ...l, [k]: v } : l)) }));
    setPreview(null);
  }
  async function doPreview() {
    const p = quoteProblems(q);
    setHints(p);
    if (p.length) return;
    const res = await tasksApi.previewQuote(tenantId, d.task.id, quoteBody(q));
    if (res.ok) {
      setPreview(res.data);
      setProblem(null);
    } else setProblem(res.problem);
  }
  async function issue(e: FormEvent) {
    e.preventDefault();
    if (!preview) return;
    const res = await tasksApi.issueQuote(tenantId, d.task.id, quoteBody(q));
    if (res.ok) onDone(res.data, "Quote issued to the client.");
    else setProblem(res.problem);
  }

  return (
    <form onSubmit={issue} className="mt-6 space-y-4 border-t border-line-soft pt-5">
      <h3 className="font-sans text-base font-semibold tracking-normal">Prepare a quote</h3>
      <p className="text-xs text-ink-soft">
        The Base Standard sets no prices (GAP-PAY-01): enter each line&apos;s quantity and unit price. The platform calculates
        the amounts, the total and the advance ({d.engagement.advance_percent ?? "none"}
        {d.engagement.payment_model === "advance_balance" ? "%" : ""} from the engagement) in {d.engagement.fee_currency}.
      </p>
      <div className="grid gap-4 sm:grid-cols-2">
        <SelectField label="Pricing model" value={q.pricing_model} onChange={(e) => set("pricing_model", e.target.value as QuoteForm["pricing_model"])}>
          <option value="per_document">Per-document tiers</option>
          <option value="fixed_fee">Fixed-fee package</option>
          {d.engagement.payment_model === "retainer" ? <option value="retainer_volume">Monthly retainer by volume band</option> : null}
        </SelectField>
        {d.task.state !== "draft" ? (
          <SelectField label="For change request" value={q.change_request_id ?? ""} onChange={(e) => set("change_request_id", e.target.value || null)}>
            {openChange.map((c) => (
              <option key={c.id} value={c.id}>
                {c.description.slice(0, 60)}
              </option>
            ))}
          </SelectField>
        ) : null}
      </div>
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Lines</legend>
        {q.lines.map((l, i) => (
          <div key={i} className="grid gap-2 sm:grid-cols-[1fr_8rem_10rem_auto]">
            <Field label={`Line ${i + 1}`} value={l.description} onChange={(e) => setLine(i, "description", e.target.value)} />
            <Field label="Quantity" inputMode="decimal" value={l.quantity} onChange={(e) => setLine(i, "quantity", e.target.value)} />
            <Field label="Unit price" inputMode="decimal" value={l.unit_price} onChange={(e) => setLine(i, "unit_price", e.target.value)} />
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="self-end"
              disabled={q.lines.length === 1}
              onClick={() => set("lines", q.lines.filter((_, j) => j !== i))}
            >
              Remove
            </Button>
          </div>
        ))}
        <Button type="button" variant="secondary" size="sm" onClick={() => set("lines", [...q.lines, { description: "", quantity: "1", unit_price: "" }])}>
          Add a line
        </Button>
      </fieldset>
      <fieldset>
        <legend className="text-sm font-medium">Complexity factors (Base Standard 9.2)</legend>
        <div className="mt-2 grid gap-3 sm:grid-cols-4">
          <Field label="Documents" inputMode="numeric" value={q.document_count} onChange={(e) => set("document_count", e.target.value)} />
          <Field label="Bank accounts" inputMode="numeric" value={q.bank_accounts} onChange={(e) => set("bank_accounts", e.target.value)} />
          <Field label="Entities" inputMode="numeric" value={q.entities} onChange={(e) => set("entities", e.target.value)} />
          <Field label="Backlog (months)" inputMode="numeric" value={q.backlog_months} onChange={(e) => set("backlog_months", e.target.value)} />
        </div>
        <div className="mt-2 flex flex-wrap gap-4 text-sm">
          {(["foreign_currency", "payroll", "inventory", "rush"] as const).map((k) => (
            <label key={k} className="flex items-center gap-2">
              <input type="checkbox" checked={q[k]} onChange={(e) => set(k, e.target.checked)} />
              {k === "foreign_currency" ? "Foreign currency" : k === "rush" ? "Urgent (rush)" : k[0]?.toUpperCase() + k.slice(1)}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <TextArea label="What the quote includes" value={q.includes} onChange={(e) => set("includes", e.target.value)} />
        <TextArea label="What triggers a re-quote" value={q.requote_triggers} onChange={(e) => set("requote_triggers", e.target.value)} />
      </div>
      <Field label="Valid until (at most 90 days)" type="date" value={q.valid_until} onChange={(e) => set("valid_until", e.target.value)} />
      {hints.length ? (
        <Alert kind="error">
          <ul className="list-disc pl-5">
            {hints.map((h) => (
              <li key={h}>{h}</li>
            ))}
          </ul>
        </Alert>
      ) : null}
      <ProblemAlert problem={problem} />
      {preview ? (
        <div className="rounded-md bg-paper p-4 text-sm">
          <p className="font-semibold">Calculated by the platform</p>
          <ul className="mt-2 space-y-1">
            {preview.lines.map((l, i) => (
              <li key={i} className="flex justify-between gap-4">
                <span>
                  {l.description} ({l.quantity} × {l.unit_price})
                </span>
                <span className="font-mono">{formatMoney(l.amount, preview.currency)}</span>
              </li>
            ))}
          </ul>
          <p className="mt-2 flex justify-between font-semibold">
            <span>Total</span>
            <span className="font-mono">{formatMoney(preview.subtotal, preview.currency)}</span>
          </p>
          {preview.advance_amount ? (
            <p className="flex justify-between text-ink-soft">
              <span>Advance ({preview.advance_percent}%)</span>
              <span className="font-mono">{formatMoney(preview.advance_amount, preview.currency)}</span>
            </p>
          ) : null}
        </div>
      ) : null}
      <div className="flex gap-3">
        <Button type="button" variant="secondary" onClick={() => void doPreview()}>
          Calculate
        </Button>
        <Button type="submit" disabled={!preview}>
          Issue quote
        </Button>
      </div>
    </form>
  );
}

function ChecklistPanel({
  d,
  tenantId,
  canUpload,
  onDone,
  onProblem,
}: {
  d: TaskDetail;
  tenantId: string;
  canUpload: boolean;
  onDone: (n: TaskDetail, m: string) => void;
  onProblem: (p: Problem | null) => void;
}) {
  const c = d.checklist;
  return (
    <Panel
      title="Documents checklist"
      description="Base Standard 9.5: the records each service needs, so gaps are found early."
      actions={
        <Badge tone={c.complete ? "ok" : "warn"}>
          {c.complete ? "All required documents provided" : `${c.required_missing} required still needed`}
        </Badge>
      }
    >
      {c.pack.status === "draft" ? (
        <p className="mb-3 text-xs text-ink-soft">
          Checklist {c.pack.id} {c.pack.version} is a draft awaiting the Reviewer of Record&apos;s approval.
        </p>
      ) : null}
      <ul className="divide-y divide-line-soft">
        {c.items.map((item) => (
          <ChecklistRow
            key={item.id}
            item={item}
            tenantId={tenantId}
            taskId={d.task.id}
            canUpload={canUpload && d.can.attach}
            onDone={onDone}
            onProblem={onProblem}
          />
        ))}
      </ul>
    </Panel>
  );
}

function ChecklistRow({
  item,
  tenantId,
  taskId,
  canUpload,
  onDone,
  onProblem,
}: {
  item: ChecklistItem;
  tenantId: string;
  taskId: string;
  canUpload: boolean;
  onDone: (n: TaskDetail, m: string) => void;
  onProblem: (p: Problem | null) => void;
}) {
  const file = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [na, setNa] = useState(false);
  const [note, setNote] = useState("");
  const tone = { needed: item.required ? "warn" : "neutral", provided: "ok", not_applicable: "neutral" } as const;
  const label = { needed: item.required ? "Required" : "Optional", provided: "Provided", not_applicable: "Not applicable" };

  async function upload(f: File) {
    setBusy("Uploading and scanning…");
    const up = await uploadDocument(tenantId, f, "bookkeeping");
    if (!up.ok) {
      setBusy(null);
      onProblem(up.problem);
      return;
    }
    const res = await tasksApi.attach(tenantId, taskId, item.id, up.data.id);
    setBusy(null);
    if (res.ok) onDone(res.data, `${f.name} attached to ${item.title}.`);
    else onProblem(res.problem);
  }

  return (
    <li className="py-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-xl">
          <p className="font-medium">{item.title}</p>
          {item.hint ? <p className="text-xs text-ink-soft">{item.hint}</p> : null}
          {item.note ? <p className="text-xs text-ink-soft">Note: {item.note}</p> : null}
          {item.documents.length ? (
            <ul className="mt-1 space-y-0.5 text-sm">
              {item.documents.map((doc) => (
                <li key={doc.document_id} className="flex items-center gap-2">
                  <span>{doc.file_name}</span>
                  {canUpload ? (
                    <button
                      type="button"
                      className="text-xs text-fail hover:underline"
                      onClick={async () => {
                        const res = await tasksApi.detach(tenantId, taskId, item.id, doc.document_id);
                        if (res.ok) onDone(res.data, `${doc.file_name} detached.`);
                        else onProblem(res.problem);
                      }}
                    >
                      Detach
                    </button>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={tone[item.status]} dot>
            {label[item.status]}
          </Badge>
          {canUpload ? (
            <>
              <input
                ref={file}
                type="file"
                className="hidden"
                aria-label={`Upload for ${item.title}`}
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void upload(f);
                  e.target.value = "";
                }}
              />
              <Button size="sm" variant="secondary" disabled={busy !== null} onClick={() => file.current?.click()}>
                {busy ?? "Upload"}
              </Button>
              {!item.required && item.status === "needed" ? (
                <Button size="sm" variant="ghost" onClick={() => setNa((v) => !v)}>
                  Not applicable
                </Button>
              ) : null}
              {item.status === "not_applicable" ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={async () => {
                    const res = await tasksApi.markItem(tenantId, taskId, item.id, "needed", null);
                    if (res.ok) onDone(res.data, `${item.title} is needed again.`);
                    else onProblem(res.problem);
                  }}
                >
                  Needed after all
                </Button>
              ) : null}
            </>
          ) : null}
        </div>
      </div>
      {na ? (
        <form
          className="mt-2 flex flex-wrap items-end gap-2"
          onSubmit={async (e) => {
            e.preventDefault();
            const res = await tasksApi.markItem(tenantId, taskId, item.id, "not_applicable", note.trim());
            setNa(false);
            if (res.ok) onDone(res.data, `${item.title} marked not applicable.`);
            else onProblem(res.problem);
          }}
        >
          <div className="min-w-72 flex-1">
            <Field label="Why does it not apply?" value={note} onChange={(e) => setNote(e.target.value)} minLength={5} />
          </div>
          <Button type="submit" size="sm" disabled={note.trim().length < 5}>
            Save
          </Button>
        </form>
      ) : null}
    </li>
  );
}

function ChangesPanel({
  d,
  tenantId,
  canRaise,
  onDone,
  onProblem,
}: {
  d: TaskDetail;
  tenantId: string;
  canRaise: boolean;
  onDone: (n: TaskDetail, m: string) => void;
  onProblem: (p: Problem | null) => void;
}) {
  const [kind, setKind] = useState<"extra_scope" | "client_rework">("extra_scope");
  const [text, setText] = useState("");
  if (!d.can.raise_change && d.change_requests.length === 0) return null;
  const label = { extra_scope: "Extra scope", client_rework: "Rework from missing or late information" };
  return (
    <Panel
      title="Change requests"
      description="Base Standard 9.4: extra documents, periods or services get a revised quote; work on them starts only after you accept it. Rework caused by AZINCO's own error is never charged."
    >
      {d.change_requests.length === 0 ? <p className="text-sm text-ink-soft">None.</p> : null}
      <ul className="space-y-2 text-sm">
        {d.change_requests.map((c) => (
          <li key={c.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line-soft px-3 py-2">
            <span>
              <span className="font-medium">{label[c.kind]}</span>: {c.description}
            </span>
            <span className="flex items-center gap-2">
              <Badge tone={c.status === "accepted" ? "ok" : c.status === "declined" || c.status === "withdrawn" ? "neutral" : "brand"}>
                {c.status}
              </Badge>
              {canRaise && (c.status === "open" || c.status === "quoted") ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={async () => {
                    const res = await tasksApi.withdrawChange(tenantId, d.task.id, c.id);
                    if (res.ok) onDone(res.data, "Change request withdrawn.");
                    else onProblem(res.problem);
                  }}
                >
                  Withdraw
                </Button>
              ) : null}
            </span>
          </li>
        ))}
      </ul>
      {canRaise && d.can.raise_change ? (
        <form
          className="mt-4 grid gap-3 sm:grid-cols-[14rem_1fr_auto]"
          onSubmit={async (e) => {
            e.preventDefault();
            const res = await tasksApi.raiseChange(tenantId, d.task.id, kind, text.trim());
            if (res.ok) {
              setText("");
              onDone(res.data, "Change request sent. AZINCO will quote it.");
            } else onProblem(res.problem);
          }}
        >
          <SelectField label="Kind" value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
            <option value="extra_scope">Extra scope</option>
            <option value="client_rework">Rework from missing or late information</option>
          </SelectField>
          <Field label="What is needed" value={text} onChange={(e) => setText(e.target.value)} minLength={10} />
          <Button type="submit" className="self-end" disabled={text.trim().length < 10}>
            Raise
          </Button>
        </form>
      ) : null}
    </Panel>
  );
}

export function NoTasks({ children }: { children: ReactNode }) {
  return <Empty title="No tasks yet">{children}</Empty>;
}
