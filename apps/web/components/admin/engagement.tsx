"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { LetterView } from "@/components/engagement/letter";
import { BandBadge, ProblemAlert, SelectField } from "@/components/kyc/shared";
import { BackLink, Empty, Loading, TextArea } from "@/components/review/parts";
import { Badge, Button, ButtonLink, PageHeader, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import {
  type Engagement,
  engagementApi,
  FIELD_LABEL,
  fieldsFor,
  type PaymentModel,
  type Preview,
  STATUS_LABEL,
  STATUS_TONE,
  type TermsForm,
  termsBody,
  termsProblems,
  type Workspace,
} from "@/lib/engagement/api";
import { formatDate, formatDateTime } from "@/lib/review/format";

function initialForm(ws: Workspace): TermsForm {
  const d = ws.options.defaults;
  const firstMode = ws.availability.delivery_modes.find((m) => m.available);
  return {
    services: ["bookkeeping", "bank_reconciliation"],
    period_start: "",
    period_end: "",
    delivery_mode: firstMode ? firstMode.code : "",
    payment_model: "advance_balance",
    funds_handling: "ledger",
    fee_currency: d.fee_currency,
    advance_percent: "50",
    credit_limit: "",
    monthly_fee: "",
    included_documents: "",
    overage_rate: "",
    notice_days: "30",
    invoice_due_days: String(d.invoice_due_days),
    turnaround_days: String(d.turnaround_days),
    response_period_days: String(d.response_period_days),
    revision_rounds: String(d.revision_rounds),
  };
}

/**
 * Platform Admin: issue the engagement letter for one accepted client (Base Standard §9.1, §9.3,
 * §3, §5.3; ADR-0025). Only delivery modes approved for the jurisdiction can be chosen; Mode A
 * and segregated funds stay off until they are enabled through their approval path.
 */
export function EngagementAdmin({ tenantId }: { tenantId: string }) {
  const router = useRouter();
  const [ws, setWs] = useState<Workspace | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void engagementApi.workspace(tenantId).then((res) => {
      if (cancelled) return;
      if (res.ok) setWs(res.data);
      else if (res.problem.status === 401) router.replace("/login");
      else setProblem(res.problem);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, version, router]);

  if (!ws) {
    return problem ? <ProblemAlert problem={problem} /> : <Loading />;
  }
  const a = ws.availability;
  return (
    <div className="space-y-8">
      <BackLink href="/admin/clients">All clients</BackLink>
      <PageHeader
        actions={
          ws.in_force ? (
            <ButtonLink href={`/admin/clients/${tenantId}/tasks`} variant="secondary">
              Tasks and quotes
            </ButtonLink>
          ) : null
        }
        title={ws.client.name}
        description={`${a.jurisdiction?.name ?? ws.client.jurisdiction} · ${ws.client.base_currency} · organisation ${ws.client.status}`}
        status={
          ws.in_force ? (
            <Badge tone="ok" dot>
              Engagement in force
            </Badge>
          ) : ws.offer ? (
            <Badge tone="brand" dot>
              Letter offered
            </Badge>
          ) : (
            <Badge tone="warn" dot>
              No engagement
            </Badge>
          )
        }
      />
      {notice ? <Alert kind="success">{notice}</Alert> : null}
      <ProblemAlert problem={problem} />

      <div className="grid gap-6 lg:grid-cols-2">
        <Panel title="Client acceptance" description="Base Standard 9.6: a letter is issued only to an accepted client.">
          {ws.acceptance ? (
            <dl className="grid gap-y-2 text-sm">
              <div className="flex justify-between gap-4">
                <dt className="text-ink-soft">Decision</dt>
                <dd>
                  <Badge tone={ws.acceptance.decision === "accepted" ? "ok" : "fail"} dot>
                    {ws.acceptance.decision === "accepted" ? "Accepted" : "Rejected"}
                  </Badge>
                </dd>
              </div>
              <div className="flex justify-between gap-4">
                <dt className="text-ink-soft">By</dt>
                <dd>
                  {ws.acceptance.decided_by_name ?? "—"}, {formatDateTime(ws.acceptance.decided_at)}
                </dd>
              </div>
              {ws.acceptance.final_band ? (
                <div className="flex justify-between gap-4">
                  <dt className="text-ink-soft">Risk</dt>
                  <dd>
                    <BandBadge band={ws.acceptance.final_band} />
                  </dd>
                </div>
              ) : null}
            </dl>
          ) : (
            <p className="text-sm text-ink-soft">No decision yet. The reviewer completes KYC, screening and risk first.</p>
          )}
        </Panel>
        <Panel title="Approval basis" description="Letters for real clients need approved, active policies.">
          <ul className="space-y-2 text-sm">
            {a.checks.map((c) => (
              <li key={c.policy} className="flex items-start gap-2">
                <span aria-hidden className={c.met ? "text-ok" : "text-warn"}>
                  {c.met ? "✓" : "!"}
                </span>
                <span>
                  <span className="font-medium">{c.policy}</span>: {c.detail}
                </span>
              </li>
            ))}
          </ul>
          {!a.production_ready ? (
            <p className="mt-3 text-xs text-ink-soft">
              Until these are met, letters are marked as drafts and are for testing only.
            </p>
          ) : null}
        </Panel>
      </div>

      {ws.offer ? (
        <CurrentPanel
          tenantId={tenantId}
          e={ws.offer}
          action="withdraw"
          onDone={(m) => {
            setNotice(m);
            reload();
          }}
        />
      ) : null}
      {ws.in_force ? (
        <CurrentPanel
          tenantId={tenantId}
          e={ws.in_force}
          action="terminate"
          onDone={(m) => {
            setNotice(m);
            reload();
          }}
        />
      ) : null}

      {ws.can_issue ? (
        <IssuePanel
          key={`${version}`}
          ws={ws}
          tenantId={tenantId}
          onIssued={() => {
            setNotice("The engagement letter was issued. The client can now read and accept it.");
            reload();
          }}
        />
      ) : (
        <Empty title="No letter can be issued yet">The client must first be accepted by a reviewer.</Empty>
      )}

      {ws.history.length > 0 ? <History items={ws.history} /> : null}
    </div>
  );
}

function IssuePanel({ ws, tenantId, onIssued }: { ws: Workspace; tenantId: string; onIssued: () => void }) {
  const [f, setF] = useState<TermsForm>(() => initialForm(ws));
  const [preview, setPreview] = useState<Preview | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [hints, setHints] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const a = ws.availability;

  function set<K extends keyof TermsForm>(key: K, value: TermsForm[K]) {
    setF((old) => ({ ...old, [key]: value }));
    setPreview(null);
  }

  function check(): boolean {
    const p = termsProblems(f);
    setHints(p);
    return p.length === 0;
  }

  async function doPreview() {
    if (!check()) return;
    setBusy(true);
    setProblem(null);
    const res = await engagementApi.preview(tenantId, termsBody(f));
    setBusy(false);
    if (res.ok) setPreview(res.data);
    else setProblem(res.problem);
  }

  async function issue(e: FormEvent) {
    e.preventDefault();
    if (!check() || !preview) return;
    setBusy(true);
    setProblem(null);
    const res = await engagementApi.issue(tenantId, termsBody(f));
    setBusy(false);
    if (res.ok) onIssued();
    else setProblem(res.problem);
  }

  const money = fieldsFor(f.payment_model);
  return (
    <Panel
      title={ws.offer ? "Issue a replacement letter" : "Issue the engagement letter"}
      description={`The letter is open for ${ws.options.offer_valid_days} days. A new letter replaces any open one; the engagement in force stays until the client accepts the new one.`}
    >
      <form onSubmit={issue} className="space-y-6">
        <fieldset>
          <legend className="text-sm font-medium">Services</legend>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            {ws.options.services.map((s) => (
              <label key={s.code} className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={f.services.includes(s.code)}
                  onChange={(e) =>
                    set(
                      "services",
                      e.target.checked ? [...f.services, s.code] : f.services.filter((x) => x !== s.code),
                    )
                  }
                />
                <span>{s.title}</span>
              </label>
            ))}
          </div>
        </fieldset>

        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Period from" type="date" value={f.period_start} onChange={(e) => set("period_start", e.target.value)} required />
          <Field label="Period to" type="date" value={f.period_end} onChange={(e) => set("period_end", e.target.value)} required />
          <Field
            label="Fee currency"
            value={f.fee_currency}
            maxLength={3}
            onChange={(e) => set("fee_currency", e.target.value.toUpperCase())}
            hint="Three letters, for example PKR or GBP."
          />
        </div>

        <fieldset>
          <legend className="text-sm font-medium">Delivery mode</legend>
          <p className="text-xs text-ink-soft">
            Approved for {a.jurisdiction?.code ?? "this jurisdiction"} by {a.delivery_policy.code} (
            {a.delivery_policy.status}).
          </p>
          <div className="mt-2 space-y-2">
            {a.delivery_modes.map((m) => (
              <label
                key={m.code}
                className={`flex items-start gap-2 rounded-md border px-3 py-2 text-sm ${m.available ? "border-line" : "border-line-soft text-ink-faint"}`}
              >
                <input
                  type="radio"
                  name="delivery_mode"
                  className="mt-1"
                  disabled={!m.available}
                  checked={f.delivery_mode === m.code}
                  onChange={() => set("delivery_mode", m.code)}
                />
                <span>
                  <span className="font-medium">{m.title}</span>
                  {m.reason ? <span className="block text-xs">{m.reason}</span> : null}
                </span>
              </label>
            ))}
          </div>
        </fieldset>

        <div className="grid gap-4 sm:grid-cols-2">
          <SelectField
            label="Payment model"
            value={f.payment_model}
            onChange={(e) => set("payment_model", e.target.value as PaymentModel)}
            hint="Base Standard 9.3. Final deliverables are released only after payment under every model."
          >
            {ws.options.payment_models.map((p) => (
              <option key={p.code} value={p.code}>
                {p.title}
              </option>
            ))}
          </SelectField>
          <SelectField
            label="Advance funds"
            value={f.funds_handling}
            onChange={(e) => set("funds_handling", e.target.value as TermsForm["funds_handling"])}
            hint="Option B stays disabled until the Reviewer of Record and counsel approve it for the jurisdiction."
          >
            {ws.options.funds_handling.map((o) => (
              <option key={o.code} value={o.code} disabled={!o.available}>
                {o.title}
                {o.available ? "" : " (disabled)"}
              </option>
            ))}
          </SelectField>
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {money.map((field) => (
            <Field
              key={field}
              label={FIELD_LABEL[field] ?? field}
              inputMode="decimal"
              value={String(f[field])}
              onChange={(e) => set(field, e.target.value)}
              hint={field === "credit_limit" || field === "monthly_fee" || field === "overage_rate" ? f.fee_currency : undefined}
            />
          ))}
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Invoice due (days)" inputMode="numeric" value={f.invoice_due_days} onChange={(e) => set("invoice_due_days", e.target.value)} />
          <Field label="Turnaround target (business days)" inputMode="numeric" value={f.turnaround_days} onChange={(e) => set("turnaround_days", e.target.value)} />
          <Field label="Client response period (days)" inputMode="numeric" value={f.response_period_days} onChange={(e) => set("response_period_days", e.target.value)} hint="Base Standard 9.5" />
          <Field label="Revision rounds per task" inputMode="numeric" value={f.revision_rounds} onChange={(e) => set("revision_rounds", e.target.value)} />
        </div>

        {hints.length > 0 ? (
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
          <div className="space-y-3">
            {preview.draft ? (
              <Alert kind="info">
                The letter template ({a.template.id} {a.template.version}) awaits counsel approval (ENG-01). This
                letter is marked as a draft and is for testing only.
              </Alert>
            ) : null}
            <LetterView text={preview.letter_text} sha256={preview.letter_sha256} />
          </div>
        ) : null}

        <div className="flex flex-wrap gap-3">
          <Button type="button" variant="secondary" onClick={() => void doPreview()} disabled={busy}>
            {busy && !preview ? "Preparing…" : "Preview the letter"}
          </Button>
          <Button type="submit" disabled={busy || !preview}>
            Issue to the client
          </Button>
          {!preview ? <span className="self-center text-xs text-ink-soft">Preview the letter before issuing it.</span> : null}
        </div>
      </form>
    </Panel>
  );
}

function CurrentPanel({
  tenantId,
  e,
  action,
  onDone,
}: {
  tenantId: string;
  e: Engagement & { letter_text: string };
  action: "withdraw" | "terminate";
  onDone: (message: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  async function end(ev: FormEvent) {
    ev.preventDefault();
    setBusy(true);
    const res = await engagementApi.end(tenantId, e.id, action, reason.trim());
    setBusy(false);
    if (res.ok) onDone(action === "withdraw" ? "The letter was withdrawn." : "The engagement was ended.");
    else setProblem(res.problem);
  }

  const offered = e.status === "issued";
  return (
    <Panel
      title={offered ? "Letter offered to the client" : "Engagement in force"}
      description={`${e.delivery_mode_title} · ${e.payment_model_title} · ${formatDate(e.period_start)} to ${formatDate(e.period_end)}`}
      actions={
        <Button variant="secondary" size="sm" onClick={() => setOpen((o) => !o)}>
          {offered ? "Withdraw" : "End engagement"}
        </Button>
      }
    >
      <dl className="mb-4 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
        <div>
          <dt className="text-ink-soft">Issued</dt>
          <dd>
            {formatDateTime(e.issued_at)}
            {e.issued_by_name ? ` by ${e.issued_by_name}` : ""}
          </dd>
        </div>
        {offered ? (
          <div>
            <dt className="text-ink-soft">Open until</dt>
            <dd>{formatDateTime(e.offer_expires_at)}</dd>
          </div>
        ) : e.signature ? (
          <div>
            <dt className="text-ink-soft">Accepted by</dt>
            <dd>
              {e.signature.signer_name}, {e.signature.signer_title} ({formatDateTime(e.signature.signed_at)})
            </dd>
          </div>
        ) : null}
        <div>
          <dt className="text-ink-soft">Basis</dt>
          <dd>{e.production_ready ? "Approved policies" : <Badge tone="warn">Draft, testing only</Badge>}</dd>
        </div>
      </dl>
      {open ? (
        <form onSubmit={end} className="mb-4 space-y-3 rounded-md border border-line-soft p-4">
          <TextArea
            label={offered ? "Why is the letter withdrawn?" : "Why does the engagement end?"}
            value={reason}
            onChange={(ev) => setReason(ev.target.value)}
            minLength={10}
            maxLength={2000}
            required
          />
          <ProblemAlert problem={problem} />
          <Button type="submit" disabled={busy || reason.trim().length < 10}>
            {offered ? "Withdraw the letter" : "End the engagement"}
          </Button>
        </form>
      ) : null}
      <LetterView text={e.letter_text} sha256={e.letter_sha256} />
    </Panel>
  );
}

function History({ items }: { items: Engagement[] }) {
  return (
    <Panel title="History">
      <table className="w-full text-sm">
        <thead className="text-left text-ink-soft">
          <tr>
            <th className="pb-2 font-medium">Issued</th>
            <th className="pb-2 font-medium">Mode and model</th>
            <th className="pb-2 font-medium">Period</th>
            <th className="pb-2 font-medium">Status</th>
            <th className="pb-2 font-medium">Note</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line-soft">
          {items.map((h) => (
            <tr key={h.id}>
              <td className="py-2">{formatDateTime(h.issued_at)}</td>
              <td className="py-2">
                {h.delivery_mode_title}
                <span className="block text-xs text-ink-soft">{h.payment_model_title}</span>
              </td>
              <td className="py-2">
                {formatDate(h.period_start)} to {formatDate(h.period_end)}
              </td>
              <td className="py-2">
                <Badge tone={STATUS_TONE[h.status]}>{STATUS_LABEL[h.status]}</Badge>
              </td>
              <td className="py-2 text-ink-soft">{h.end_reason ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}
