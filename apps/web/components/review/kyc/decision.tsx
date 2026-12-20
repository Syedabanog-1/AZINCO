"use client";

import { type FormEvent, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { BandBadge, ProblemAlert, SelectField } from "@/components/kyc/shared";
import { TextArea } from "@/components/review/parts";
import { Badge, Button, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import { type AcceptanceDetail, CHECK_LABEL, kycApi, shortHash } from "@/lib/kyc/api";
import { formatDateTime } from "@/lib/review/format";

/** Acceptance prerequisites and the decision (BS §9.6, §8.7; ADR-0024). */
export function ReviewDecision({
  tenantId,
  detail,
  onChange,
}: {
  tenantId: string;
  detail: AcceptanceDetail;
  onChange: () => void;
}) {
  const [decision, setDecision] = useState<"accepted" | "rejected">("accepted");
  const [conflict, setConflict] = useState<"no_conflict" | "conflict_managed">("no_conflict");
  const [conflictNote, setConflictNote] = useState("");
  const [reason, setReason] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const current = detail.current_decision;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    const res = await kycApi.decide(tenantId, {
      decision,
      conflict_check: conflict,
      ...(conflict === "conflict_managed" ? { conflict_note: conflictNote.trim() } : {}),
      reason: reason.trim(),
    });
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    setReason("");
    setConflictNote("");
    onChange();
  }

  return (
    <Panel
      title={<span id="decision">Acceptance decision</span>}
      description="Accepting needs every prerequisite met and your verified licence for the client's jurisdiction."
    >
      <div className="space-y-5">
        {current ? (
          <div className="rounded-md border border-line p-4 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={current.decision === "accepted" ? "ok" : "fail"} dot>
                {current.decision === "accepted" ? "Accepted" : "Rejected"}
              </Badge>
              {current.final_band ? <BandBadge band={current.final_band} /> : null}
              {!current.production_ready ? <Badge tone="warn">On draft policies (testing)</Badge> : null}
            </div>
            <p className="mt-2">
              {current.decided_by_name ?? "Reviewer"} · {formatDateTime(current.decided_at)} · licence for{" "}
              {current.jurisdiction ?? "—"}: {current.licence_status} · basis {shortHash(current.basis_sha256)}
            </p>
            <p className="mt-1 text-ink-soft">Reason: {current.reason}</p>
            {current.conflict_note ? <p className="mt-1 text-ink-soft">Conflict: {current.conflict_note}</p> : null}
          </div>
        ) : null}

        <ul className="space-y-2">
          {detail.checks.map((c) => (
            <li key={c.code} className="flex items-start gap-3 text-sm">
              <span
                aria-hidden
                className={`mt-0.5 inline-flex size-5 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                  c.met ? "bg-ok-tint text-ok" : "bg-fail-tint text-fail"
                }`}
              >
                {c.met ? "✓" : "!"}
              </span>
              <span>
                <span className="font-medium">{CHECK_LABEL[c.code] ?? c.code}:</span>{" "}
                <span className="sr-only">{c.met ? "met." : "not met."}</span>
                {c.detail}
              </span>
            </li>
          ))}
        </ul>
        {detail.gaps.map((g) => (
          <Alert key={g} kind="info">{g}</Alert>
        ))}
        {!detail.basis.production_ready ? (
          <Alert kind="info">
            The KYC, risk and sanctions settings are drafts awaiting approval. A decision now is recorded as made on
            draft policies, for testing only.
          </Alert>
        ) : null}

        <form onSubmit={(e) => void submit(e)} className="space-y-4 rounded-md border border-line bg-paper p-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <SelectField label="Decision" value={decision} onChange={(e) => setDecision(e.target.value as typeof decision)}>
              <option value="accepted">Accept the client</option>
              <option value="rejected">Do not accept the client</option>
            </SelectField>
            <SelectField
              label="Conflict of interest and independence"
              value={conflict}
              onChange={(e) => setConflict(e.target.value as typeof conflict)}
            >
              <option value="no_conflict">Checked: no conflict</option>
              <option value="conflict_managed">Conflict found and managed</option>
            </SelectField>
          </div>
          {conflict === "conflict_managed" ? (
            <TextArea
              label="How the conflict is managed"
              required
              minLength={10}
              maxLength={2000}
              value={conflictNote}
              onChange={(e) => setConflictNote(e.target.value)}
            />
          ) : null}
          <TextArea
            label="Reason"
            required
            minLength={10}
            maxLength={2000}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            hint="Recorded with your name, licence status and the time. The client sees only the outcome."
          />
          <ProblemAlert problem={problem} />
          <Button type="submit" disabled={busy || (decision === "accepted" && !detail.ready_to_accept)}>
            {decision === "accepted" ? "Accept client" : "Record rejection"}
          </Button>
          {decision === "accepted" && !detail.ready_to_accept ? (
            <p className="text-xs text-ink-soft">Accepting is possible once every prerequisite above is met.</p>
          ) : null}
        </form>
      </div>
    </Panel>
  );
}
