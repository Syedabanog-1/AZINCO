"use client";

import { type FormEvent, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { ItemStatusBadge, ProblemAlert } from "@/components/kyc/shared";
import { Empty, TextArea } from "@/components/review/parts";
import { Badge, Button, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import { documentsApi } from "@/lib/documents/api";
import {
  CLIENT_TYPE_LABEL,
  type ChecklistItem,
  basisLabel,
  type ChecklistResponse,
  datesNeeded,
  escalationLabel,
  kycApi,
  type Party,
  REQUIREMENT_LABEL,
  ROLE_LABEL,
  shortHash,
} from "@/lib/kyc/api";
import { formatDate } from "@/lib/review/format";

/** Reviewer view of the parties and the KYC document checklist, with a decision per document. */
export function ReviewChecklist({
  tenantId,
  data,
  parties,
  canDecide,
  onChange,
}: {
  tenantId: string;
  data: ChecklistResponse | null;
  parties: Party[];
  canDecide: boolean;
  onChange: () => void;
}) {
  const cl = data?.checklist ?? null;
  const owners = new Set(cl?.beneficial_owners ?? []);
  return (
    <Panel
      title={<span id="documents">KYC documents</span>}
      description="Check each document against the original or a reliable source, then verify, reject or accept an alternative."
    >
      <div className="space-y-5">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <caption className="sr-only">Parties</caption>
            <thead>
              <tr className="border-b border-line text-left text-ink-faint">
                <th scope="col" className="py-2 pr-3 font-medium">Party</th>
                <th scope="col" className="py-2 pr-3 font-medium">Roles</th>
                <th scope="col" className="py-2 pr-3 text-right font-medium">Ownership</th>
                <th scope="col" className="py-2 font-medium">Beneficial owner</th>
              </tr>
            </thead>
            <tbody>
              {parties.map((p) => (
                <tr key={p.id} className="border-b border-line-soft last:border-0">
                  <td className="py-2 pr-3 font-medium">
                    {p.full_name}
                    {p.party_kind === "organisation" ? <span className="ml-2"><Badge>Organisation</Badge></span> : null}
                  </td>
                  <td className="py-2 pr-3">
                    {p.roles.map((r) => ROLE_LABEL[r]).join(", ")}
                    {p.has_control ? " · controls" : ""}
                  </td>
                  <td className="py-2 pr-3 text-right tabular-nums">{p.ownership_percent ? `${p.ownership_percent}%` : "—"}</td>
                  <td className="py-2">{owners.has(p.id) ? <Badge tone="brand">Yes</Badge> : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {!cl ? (
          <Empty title="No document list yet">The client generates it after adding the people behind the business.</Empty>
        ) : (
          <>
            <p className="text-sm text-ink-soft">
              {CLIENT_TYPE_LABEL[cl.client_type]} · {cl.jurisdiction} · pack {cl.pack.version} ({shortHash(cl.pack.sha256)}) ·
              generated {formatDate(cl.generated_at)}. Beneficial owner test: {cl.beneficial_ownership_rule.comparison === "gt" ? "more than" : "at least"}{" "}
              {cl.beneficial_ownership_rule.threshold_percent}%
              {cl.beneficial_ownership_rule.confirmed ? "" : " (wording to be confirmed by Counsel)"}.
            </p>
            {cl.stale ? <Alert kind="error">Parties changed after this list was made; the client must generate it again.</Alert> : null}
            {cl.escalations.map((e) => (
              <Alert key={e.code + (e.party_id ?? "")} kind="error">
                <strong>{escalationLabel(e.code)}.</strong> {e.detail}
              </Alert>
            ))}
            <ul className="divide-y divide-line-soft rounded-md border border-line">
              {cl.items.map((it) => (
                <ReviewItem
                  key={it.id}
                  tenantId={tenantId}
                  item={it}
                  canDecide={canDecide && !cl.stale}
                  onChange={onChange}
                />
              ))}
            </ul>
          </>
        )}
      </div>
    </Panel>
  );
}

function ReviewItem({
  tenantId,
  item,
  canDecide,
  onChange,
}: {
  tenantId: string;
  item: ChecklistItem;
  canDecide: boolean;
  onChange: () => void;
}) {
  const [mode, setMode] = useState<"verify" | "reject" | "accept_alternative" | null>(null);
  const [issued, setIssued] = useState("");
  const [expires, setExpires] = useState("");
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const needs = datesNeeded(item.recency);

  async function open() {
    if (!item.document_id) return;
    const res = await documentsApi.downloadLink(tenantId, item.document_id);
    if (res.ok) window.open(res.data.url, "_blank", "noopener,noreferrer");
    else setProblem(res.problem);
  }

  async function decide(e: FormEvent) {
    e.preventDefault();
    if (!mode) return;
    setBusy(true);
    const res = await kycApi.decideItem(tenantId, item.id, {
      decision: mode,
      ...(note.trim() ? { note: note.trim() } : {}),
      ...(mode === "verify" && needs.issued && issued ? { issued_on: issued } : {}),
      ...(mode === "verify" && needs.expires && expires ? { expires_on: expires } : {}),
    });
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    setMode(null);
    onChange();
  }

  const canVerify = item.status === "submitted";
  const canAlternative = (item.status === "missing" || item.status === "rejected") && item.requirement_state !== "not_applicable";
  return (
    <li className="px-4 py-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-xl">
          <p className="font-medium">
            {item.title}
            {item.party ? <span className="text-ink-soft"> — {item.party.full_name}</span> : null}
          </p>
          <p className="mt-0.5 text-xs text-ink-soft">
            {REQUIREMENT_LABEL[item.requirement_state]} · {basisLabel(item.basis)} · {item.source} · {item.code}
          </p>
          {item.decision_note ? <p className="mt-1 text-xs">Note: {item.decision_note}</p> : null}
          {item.expires_on ? <p className="mt-1 text-xs">Expires {formatDate(item.expires_on)}</p> : null}
          {item.issued_on ? <p className="mt-1 text-xs">Issued {formatDate(item.issued_on)}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ItemStatusBadge status={item.status} />
          {item.document_id ? (
            <Button size="sm" variant="ghost" onClick={() => void open()}>Open document</Button>
          ) : null}
          {canDecide && canVerify ? (
            <>
              <Button size="sm" onClick={() => setMode("verify")}>Verify</Button>
              <Button size="sm" variant="secondary" onClick={() => setMode("reject")}>Reject</Button>
            </>
          ) : null}
          {canDecide && canAlternative ? (
            <Button size="sm" variant="secondary" onClick={() => setMode("accept_alternative")}>Accept an alternative</Button>
          ) : null}
        </div>
      </div>
      {mode ? (
        <form onSubmit={(e) => void decide(e)} className="mt-3 space-y-3 rounded-md border border-line bg-paper p-4">
          {mode === "verify" && needs.expires ? (
            <Field label="Expiry date on the document" type="date" required value={expires} onChange={(e) => setExpires(e.target.value)} />
          ) : null}
          {mode === "verify" && needs.issued ? (
            <Field
              label="Date the document was issued"
              type="date"
              required
              value={issued}
              onChange={(e) => setIssued(e.target.value)}
              hint="It must be no more than 90 days old."
            />
          ) : null}
          <TextArea
            label={mode === "verify" ? "Note (optional)" : "Reason"}
            required={mode !== "verify"}
            minLength={mode === "verify" ? undefined : 3}
            maxLength={1000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            hint={mode === "accept_alternative" ? "Say what you accepted instead and why it is reliable." : undefined}
          />
          <ProblemAlert problem={problem} />
          <div className="flex gap-2">
            <Button type="submit" disabled={busy}>
              {mode === "verify" ? "Verify" : mode === "reject" ? "Reject" : "Accept alternative"}
            </Button>
            <Button type="button" variant="secondary" onClick={() => setMode(null)}>Cancel</Button>
          </div>
        </form>
      ) : problem ? (
        <div className="mt-2"><ProblemAlert problem={problem} /></div>
      ) : null}
    </li>
  );
}
