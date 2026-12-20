"use client";

import { type FormEvent, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { DraftPolicyNotice, ProblemAlert } from "@/components/kyc/shared";
import { Empty, TextArea } from "@/components/review/parts";
import { Badge, Button, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import { kycApi, type SanctionsState, type ScreeningResult, shortHash, SOURCE_LABEL } from "@/lib/kyc/api";
import { formatDate, formatDateTime } from "@/lib/review/format";

const RESULT_TEXT = {
  no_match: { label: "No match", tone: "ok" },
  open: { label: "Possible match: decide", tone: "warn" },
  false_positive: { label: "False positive", tone: "neutral" },
  confirmed_match: { label: "Confirmed match", tone: "fail" },
} as const;

/** Sanctions screening (ADR-0023): run, see candidates, decide each possible match. */
export function ReviewSanctions({
  tenantId,
  state,
  canDecide,
  onChange,
}: {
  tenantId: string;
  state: SanctionsState | null;
  canDecide: boolean;
  onChange: () => void;
}) {
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  async function screen() {
    setBusy(true);
    setProblem(null);
    const res = await kycApi.screen(tenantId);
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    onChange();
  }

  if (!state) {
    return (
      <Panel title={<span id="sanctions">Sanctions screening</span>}>
        <Empty title="Not available">Sanctions screening is open to reviewers of this client.</Empty>
      </Panel>
    );
  }
  const run = state.run;
  return (
    <Panel
      title={<span id="sanctions">Sanctions screening</span>}
      description="The client and every person and organisation behind it, against the official lists."
      actions={
        canDecide ? (
          <Button size="sm" onClick={() => void screen()} disabled={busy || state.missing_sources.length > 0}>
            {busy ? "Screening" : run ? "Screen again" : "Run screening"}
          </Button>
        ) : null
      }
    >
      <div className="space-y-4">
        <DraftPolicyNotice basis={state.policy_basis} what="screening settings" />
        <ProblemAlert problem={problem} />
        {state.missing_sources.length ? (
          <Alert kind="error">
            Not imported yet: {state.missing_sources.map((s) => SOURCE_LABEL[s] ?? s).join(", ")}. See the sanctions
            list import runbook.
          </Alert>
        ) : null}
        <ul className="grid gap-2 text-sm sm:grid-cols-2">
          {state.lists.map((l) => (
            <li key={l.import_id} className="rounded-md border border-line px-3 py-2">
              <p className="font-medium">{SOURCE_LABEL[l.source] ?? l.source}</p>
              <p className="text-xs text-ink-soft">
                List of {formatDate(l.generated_on)} · imported {formatDateTime(l.imported_at)} · {l.entries} entries ·{" "}
                {shortHash(l.file_sha256)}
              </p>
              {l.out_of_date ? <Badge tone="warn">Out of date: import the latest file</Badge> : null}
            </li>
          ))}
        </ul>

        {!run ? (
          <Empty title="Not screened yet">Run the screening once the client has added everyone behind the business.</Empty>
        ) : (
          <>
            <p className="text-sm text-ink-soft">
              Screened {formatDateTime(run.screened_at)} · {run.subjects} names · {run.possible_matches} possible match(es).
            </p>
            {run.rescreen_needed ? (
              <Alert kind="error">Parties or lists changed after this screening. Screen again.</Alert>
            ) : null}
            {run.list_age_warning ? <Alert kind="info">One of the lists was older than allowed at screening.</Alert> : null}
            <ul className="divide-y divide-line-soft rounded-md border border-line">
              {run.results.map((r) => (
                <ResultRow key={r.id} tenantId={tenantId} result={r} canDecide={canDecide} onChange={onChange} />
              ))}
            </ul>
          </>
        )}
      </div>
    </Panel>
  );
}

function ResultRow({
  tenantId,
  result,
  canDecide,
  onChange,
}: {
  tenantId: string;
  result: ScreeningResult;
  canDecide: boolean;
  onChange: () => void;
}) {
  const [mode, setMode] = useState<"false_positive" | "confirmed_match" | null>(null);
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const text = RESULT_TEXT[result.status];

  async function decide(e: FormEvent) {
    e.preventDefault();
    if (!mode) return;
    const res = await kycApi.decideResult(tenantId, result.id, { decision: mode, note: note.trim() });
    if (!res.ok) return setProblem(res.problem);
    setMode(null);
    onChange();
  }

  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="font-medium">
            {result.subject_name}{" "}
            <span className="text-xs font-normal text-ink-soft">({result.subject_kind === "client" ? "client" : "party"})</span>
          </p>
          {result.decision_note ? <p className="text-xs text-ink-soft">Decision: {result.decision_note}</p> : null}
        </div>
        <div className="flex items-center gap-2">
          <Badge tone={text.tone} dot>{text.label}</Badge>
          {canDecide && result.status === "open" ? (
            <>
              <Button size="sm" variant="secondary" onClick={() => setMode("false_positive")}>False positive</Button>
              <Button size="sm" variant="secondary" onClick={() => setMode("confirmed_match")}>Confirmed match</Button>
            </>
          ) : null}
        </div>
      </div>
      {result.candidates.length ? (
        <table className="mt-2 w-full text-xs">
          <caption className="sr-only">Candidates for {result.subject_name}</caption>
          <thead>
            <tr className="text-left text-ink-faint">
              <th scope="col" className="py-1 pr-2 font-medium">Listed name</th>
              <th scope="col" className="py-1 pr-2 font-medium">List</th>
              <th scope="col" className="py-1 pr-2 font-medium">Reference</th>
              <th scope="col" className="py-1 text-right font-medium">Score</th>
            </tr>
          </thead>
          <tbody>
            {result.candidates.map((c) => (
              <tr key={c.source + c.external_ref} className="border-t border-line-soft">
                <td className="py-1 pr-2">
                  {c.matched_name}
                  {c.matched_name !== c.primary_name ? <span className="text-ink-soft"> (listed as {c.primary_name})</span> : null}
                </td>
                <td className="py-1 pr-2">{SOURCE_LABEL[c.source] ?? c.source}{c.regime ? ` · ${c.regime}` : ""}</td>
                <td className="py-1 pr-2">{c.reference ?? c.external_ref}</td>
                <td className="py-1 text-right tabular-nums">{c.score}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {mode ? (
        <form onSubmit={(e) => void decide(e)} className="mt-3 space-y-2 rounded-md border border-line bg-paper p-3">
          <TextArea
            label={mode === "false_positive" ? "Why this is not the listed person" : "Why this is the listed person"}
            required
            minLength={10}
            maxLength={2000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            hint="Compare date of birth, nationality and identity document details. This decision is final."
          />
          <ProblemAlert problem={problem} />
          <div className="flex gap-2">
            <Button type="submit" size="sm">Record decision</Button>
            <Button type="button" size="sm" variant="secondary" onClick={() => setMode(null)}>Cancel</Button>
          </div>
        </form>
      ) : null}
    </li>
  );
}
