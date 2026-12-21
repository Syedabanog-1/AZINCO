"use client";

import { type FormEvent, type ReactNode, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { BandBadge, DraftPolicyNotice, ProblemAlert, SelectField } from "@/components/kyc/shared";
import { Empty, TextArea } from "@/components/review/parts";
import { Badge, Button, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import { type Assessment, escalationLabel, kycApi, type RiskState } from "@/lib/kyc/api";
import { formatDate, formatDateTime } from "@/lib/review/format";

/** Client risk assessment (ADR-0022). The API computes every figure; the page only shows them. */
export function ReviewRisk({
  tenantId,
  state,
  canPrepare,
  canConfirm,
  isSecondReviewer,
  onChange,
}: {
  tenantId: string;
  state: RiskState | null;
  canPrepare: boolean;
  canConfirm: boolean;
  isSecondReviewer: boolean;
  onChange: () => void;
}) {
  if (!state) {
    return (
      <Panel title={<span id="risk">Risk assessment</span>}>
        <Empty title="Not available">Risk assessments are open to reviewers of this client.</Empty>
      </Panel>
    );
  }
  const titles: Titles = Object.fromEntries(
    state.pack.factors.map((f) => [f.code, { title: f.title, options: Object.fromEntries(f.options.map((o) => [o.code, o.title])) }]),
  );
  const auto = [...state.from_checklist.escalations, ...state.from_screening.escalations, ...state.from_pep.escalations];
  return (
    <Panel
      title={<span id="risk">Risk assessment</span>}
      description="Answer each factor. Points, bands and escalations are computed by the platform from the risk pack."
    >
      <div className="space-y-5">
        <DraftPolicyNotice basis={state.policy_basis} what="risk scoring settings" />
        {auto.length ? (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-ink-soft">Raised automatically:</span>
            {auto.map((c) => (
              <Badge key={c} tone="warn">{escalationLabel(c)}</Badge>
            ))}
          </div>
        ) : null}
        {state.confirmed ? <AssessmentView a={state.confirmed} title="Confirmed assessment" titles={titles} /> : null}
        {state.prepared ? (
          <AssessmentView
            a={state.prepared}
            title="Prepared, awaiting confirmation"
            titles={titles}
            action={
              !canConfirm ? null : state.prepared.needs_second_reviewer && !isSecondReviewer ? (
                <p className="max-w-xs text-right text-xs text-ink-soft">
                  High risk: a second reviewer, not the preparer, confirms this assessment.
                </p>
              ) : (
                <ConfirmButton tenantId={tenantId} a={state.prepared} onChange={onChange} />
              )
            }
          />
        ) : null}
        {canPrepare ? <PrepareForm tenantId={tenantId} state={state} onChange={onChange} /> : null}
      </div>
    </Panel>
  );
}

type Titles = Record<string, { title: string; options: Record<string, string> }>;

function AssessmentView({
  a,
  title,
  titles,
  action,
}: {
  a: Assessment;
  title: string;
  titles: Titles;
  action?: ReactNode;
}) {
  return (
    <div className="rounded-md border border-line p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="font-sans text-sm font-semibold">{title}</h3>
          <BandBadge band={a.final_band} />
          {a.prohibited ? <Badge tone="fail">Prohibited</Badge> : null}
          {a.incomplete ? <Badge tone="warn">Incomplete</Badge> : null}
          {a.stale ? <Badge tone="warn">Checklist changed: assess again</Badge> : null}
        </div>
        {action}
      </div>
      <table className="mt-3 w-full text-sm">
        <caption className="sr-only">Factor scores</caption>
        <thead>
          <tr className="border-b border-line text-left text-ink-faint">
            <th scope="col" className="py-1.5 pr-2 font-medium">Factor</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">Answer</th>
            <th scope="col" className="py-1.5 pr-2 font-medium">From</th>
            <th scope="col" className="py-1.5 text-right font-medium">Points</th>
          </tr>
        </thead>
        <tbody>
          {a.factors.map((f) => (
            <tr key={f.code} className="border-b border-line-soft last:border-0">
              <td className="py-1.5 pr-2">{titles[f.code]?.title ?? f.code}</td>
              <td className="py-1.5 pr-2">
                {f.option === "not_assessed" ? "Not assessed" : (titles[f.code]?.options[f.option] ?? f.option)}
              </td>
              <td className="py-1.5 pr-2">{f.source === "missing" ? "not assessed (full weight)" : f.source}</td>
              <td className="py-1.5 text-right tabular-nums">{f.points} / {f.weight}</td>
            </tr>
          ))}
          <tr>
            <td colSpan={3} className="pt-2 font-semibold">Total (score band {a.score_band})</td>
            <td className="pt-2 text-right font-semibold tabular-nums">{a.total} / 100</td>
          </tr>
        </tbody>
      </table>
      {a.escalations.length ? (
        <p className="mt-2 text-sm">Escalations: {a.escalations.map(escalationLabel).join(", ")}.</p>
      ) : null}
      <p className="mt-2 text-xs text-ink-soft">
        Rationale: {a.rationale} · prepared {a.prepared_at ? formatDateTime(a.prepared_at) : ""}
        {a.confirmed_at ? ` · confirmed ${formatDateTime(a.confirmed_at)}` : ""}
        {a.next_review_due ? ` · next review by ${formatDate(a.next_review_due)}` : ` · review every ${a.review_months} months`}
        {a.needs_second_reviewer ? " · needs a second reviewer to confirm" : ""}
      </p>
    </div>
  );
}

function ConfirmButton({ tenantId, a, onChange }: { tenantId: string; a: Assessment; onChange: () => void }) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  async function confirm() {
    setBusy(true);
    const res = await kycApi.confirmRisk(tenantId, a.id);
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    onChange();
  }
  return (
    <div className="space-y-2">
      <Button size="sm" disabled={busy || a.incomplete || a.stale} onClick={() => void confirm()}>
        Confirm assessment
      </Button>
      <ProblemAlert problem={problem} />
    </div>
  );
}

function PrepareForm({ tenantId, state, onChange }: { tenantId: string; state: RiskState; onChange: () => void }) {
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [flags, setFlags] = useState<string[]>([]);
  const [rationale, setRationale] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  async function prepare(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    const chosen = Object.fromEntries(Object.entries(answers).filter(([, v]) => v !== ""));
    const res = await kycApi.prepareRisk(tenantId, { answers: chosen, flags, rationale: rationale.trim() });
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    setAnswers({});
    setFlags([]);
    setRationale("");
    onChange();
  }

  return (
    <form onSubmit={(e) => void prepare(e)} className="space-y-4 rounded-md border border-line bg-paper p-4">
      <h3 className="font-sans text-sm font-semibold">Prepare a new assessment</h3>
      {state.from_checklist.checklist_id === null ? (
        <Alert kind="info">There is no KYC checklist yet; identity counts as incomplete.</Alert>
      ) : null}
      <div className="grid gap-4 sm:grid-cols-2">
        {state.pack.factors.map((f) => {
          const floor = f.derived ? state.from_checklist.values[f.code] : undefined;
          const floorPoints = f.options.find((o) => o.code === floor)?.points ?? 0;
          return (
            <SelectField
              key={f.code}
              label={`${f.title} (up to ${f.weight})`}
              value={answers[f.code] ?? ""}
              onChange={(e) => setAnswers({ ...answers, [f.code]: e.target.value })}
              hint={
                f.derived
                  ? `From the KYC checklist: ${f.options.find((o) => o.code === floor)?.title ?? "not available"}. You may only raise it.`
                  : undefined
              }
            >
              <option value="">{f.derived ? "As the checklist shows" : "Not assessed (counts full weight)"}</option>
              {f.options
                .filter((o) => !f.derived || o.points >= floorPoints)
                .map((o) => (
                  <option key={o.code} value={o.code}>{o.title} ({o.points})</option>
                ))}
            </SelectField>
          );
        })}
      </div>
      <fieldset>
        <legend className="text-sm font-medium">Mandatory escalations you are raising</legend>
        <div className="mt-2 grid gap-2 sm:grid-cols-2">
          {state.pack.manual_escalations.map((m) => (
            <label key={m.code} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={flags.includes(m.code)}
                onChange={(e) => setFlags(e.target.checked ? [...flags, m.code] : flags.filter((x) => x !== m.code))}
              />
              {m.title}
              {m.prohibits ? <Badge tone="fail">refusal</Badge> : null}
            </label>
          ))}
        </div>
      </fieldset>
      <TextArea
        label="Rationale"
        required
        minLength={10}
        maxLength={2000}
        value={rationale}
        onChange={(e) => setRationale(e.target.value)}
        hint="What you relied on for each answer."
      />
      <ProblemAlert problem={problem} />
      <Button type="submit" disabled={busy}>{busy ? "Scoring" : "Prepare assessment"}</Button>
    </form>
  );
}
