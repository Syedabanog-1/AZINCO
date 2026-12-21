"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { messageFor } from "@/lib/auth/client";
import { type Evidence, type JournalDetail, type Query, reviewApi, SOURCE_LABEL } from "@/lib/review/api";
import { formatDate, formatDateTime, parseCsv } from "@/lib/review/format";
import { EditPanel } from "./edit-panel";
import { Amount, BackLink, Loading, StatusBadge, TextArea } from "./parts";

type Action = "approve" | "reject" | "ask" | "escalate";

const ACTIONS: { key: Action; label: string; hint: string; field: string; required: boolean }[] = [
  {
    key: "approve",
    label: "Approve and post",
    hint: "Posts the journal to the client's ledger. Needs your verified licence and an MFA-verified session.",
    field: "Comment (optional)",
    required: false,
  },
  {
    key: "ask",
    label: "Ask client",
    hint: "The client sees this question in their workspace. The journal cannot be approved until it is answered.",
    field: "Question for the client",
    required: true,
  },
  {
    key: "escalate",
    label: "Escalate",
    hint: "Another reviewer must resolve it before the journal can be approved. The client does not see it.",
    field: "What needs a second opinion",
    required: true,
  },
  {
    key: "reject",
    label: "Reject",
    hint: "Discards the draft with your reason. Nothing is deleted; the client can upload a corrected file.",
    field: "Reason",
    required: true,
  },
];

export function JournalView({ tenantId, journalId }: { tenantId: string; journalId: string }) {
  const router = useRouter();
  const [data, setData] = useState<JournalDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [version, setVersion] = useState(0);
  const load = useCallback(async () => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void reviewApi.journal(tenantId, journalId).then((res) => {
      if (cancelled) return;
      if (res.ok) {
        setData(res.data);
        setError(null);
      } else if (res.problem.status === 401) router.replace("/login");
      else setError(messageFor(res.problem));
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, journalId, router, version]);

  if (error && !data) return <Alert kind="error">{error}</Alert>;
  if (!data) return <Loading />;

  const { journal, totals, lines, evidence, queries, approvals, revision } = data;
  const currency = lines[0]?.currency ?? "";
  const openQueries = queries.filter((q) => q.status === "open");

  return (
    <div className="space-y-8">
      <div className="space-y-4">
        <BackLink href={`/review/${tenantId}`}>Review queue</BackLink>
        <PageHeader
          title={journal.description}
          status={
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge status={journal.status} />
              <Badge>{SOURCE_LABEL[journal.source] ?? journal.source}</Badge>
              {journal.journal_no ? <Badge tone="ok">Journal no. {journal.journal_no}</Badge> : null}
            </div>
          }
          description={`Dated ${formatDate(journal.journal_date)} · prepared ${formatDateTime(journal.created_at)}`}
          actions={
            journal.status === "draft" && !editing ? (
              <Button variant="secondary" onClick={() => setEditing(true)}>
                Edit lines
              </Button>
            ) : null
          }
        />
      </div>

      {notice ? <Alert kind="success">{notice}</Alert> : null}
      {error ? <Alert kind="error">{error}</Alert> : null}

      {revision.replaced_by_journal_id ? (
        <Alert kind="info">
          This draft was replaced by a reviewer edit.{" "}
          <Link className="font-medium underline" href={`/review/${tenantId}/journals/${revision.replaced_by_journal_id}`}>
            Open the current version
          </Link>
        </Alert>
      ) : null}
      {revision.replaces_journal_id ? (
        <Alert kind="info">
          Revised by a reviewer: {revision.reason?.replace(/[.\s]+$/, "")}.{" "}
          <Link className="font-medium underline" href={`/review/${tenantId}/journals/${revision.replaces_journal_id}`}>
            See the earlier draft
          </Link>
        </Alert>
      ) : null}

      <div className="grid gap-6 xl:grid-cols-2">
        <Panel
          title={journal.status === "draft" ? "Draft journal" : "Journal"}
          description={`Amounts in ${currency}. Every line shows its evidence.`}
          actions={
            <Badge tone={totals.balanced ? "ok" : "fail"} dot>
              {totals.balanced ? "Balanced" : "Does not balance"}
            </Badge>
          }
        >
          <div className="-m-5 overflow-x-auto">
            <table className="figures w-full text-sm">
              <caption className="sr-only">Journal lines</caption>
              <thead>
                <tr className="border-b border-line text-left text-ink-faint">
                  <th scope="col" className="py-2 pr-2 pl-5 font-medium">Account</th>
                  <th scope="col" className="px-2 py-2 text-right font-medium">Debit</th>
                  <th scope="col" className="py-2 pr-5 pl-2 text-right font-medium">Credit</th>
                </tr>
              </thead>
              <tbody>
                {lines.map((l) => (
                  <tr key={l.line_no} className="border-b border-line-soft align-top">
                    <td className="py-3 pr-2 pl-5">
                      <span className="font-medium">
                        {l.account_code} {l.account_name}
                      </span>
                      <span className="mt-0.5 block text-xs text-ink-faint">
                        {l.memo ?? "No memo"} ·{" "}
                        {l.evidence_type === "opening"
                          ? "Evidence: opening trial balance"
                          : l.evidence_type === "manual_with_approval"
                            ? "Entered by reviewer"
                            : `Evidence: ${l.evidence_type}`}
                      </span>
                    </td>
                    <td className="px-2 py-3 text-right">
                      <Amount value={l.debit} />
                    </td>
                    <td className="py-3 pr-5 pl-2 text-right">
                      <Amount value={l.credit} />
                    </td>
                  </tr>
                ))}
                <tr>
                  <td className="py-3 pr-2 pl-5 font-semibold">Total, {currency}</td>
                  <td className="px-2 py-3 text-right">
                    <span className="border-b-[3px] border-double border-ink pb-0.5">
                      <Amount value={totals.debit} strong />
                    </span>
                  </td>
                  <td className="py-3 pr-5 pl-2 text-right">
                    <span className="border-b-[3px] border-double border-ink pb-0.5">
                      <Amount value={totals.credit} strong />
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </Panel>

        <div className="space-y-6">
          {evidence.length === 0 ? (
            <Panel title="Source evidence">
              <p className="text-sm text-ink-soft">No source document is attached to this journal.</p>
            </Panel>
          ) : (
            evidence.map((e) => <EvidencePanel key={e.document_id} evidence={e} />)
          )}
        </div>
      </div>

      <QueriesPanel tenantId={tenantId} queries={queries} onChange={load} />

      {approvals.length > 0 ? (
        <Panel title="Approvals" description="Recorded by the database from the signed-in reviewer (BS §8.7).">
          <ul className="space-y-3 text-sm">
            {approvals.map((a) => (
              <li key={a.id} className="rounded-md border border-line-soft p-3">
                <p className="font-medium">
                  {a.approver_name} · {a.approver_role.replace("_", " ")} · {formatDateTime(a.decided_at)}
                </p>
                <p className="mt-1 text-ink-soft">
                  Licence {a.licence_status}
                  {a.jurisdiction ? ` for ${a.jurisdiction}` : ""}
                  {a.comment ? ` · “${a.comment}”` : ""}
                </p>
                {a.subject_hash ? (
                  <p className="mt-1 font-mono text-xs break-all text-ink-faint">Item hash {a.subject_hash}</p>
                ) : null}
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}

      {journal.status === "draft" && editing ? (
        <EditPanel tenantId={tenantId} journalId={journalId} lines={lines} onCancel={() => setEditing(false)} />
      ) : null}

      {journal.status === "draft" && !editing ? (
        <DecisionPanel
          tenantId={tenantId}
          journalId={journalId}
          openQueries={openQueries.length}
          onDone={async (status, text) => {
            setNotice(text);
            if (status === "discarded") router.push(`/review/${tenantId}`);
            await load();
          }}
        />
      ) : null}
    </div>
  );
}

function EvidencePanel({ evidence }: { evidence: Evidence }) {
  const rows = parseCsv(evidence.content);
  const [header, ...body] = rows;
  return (
    <Panel
      title="Source: opening trial balance"
      description={`${evidence.file_name} · uploaded ${formatDateTime(evidence.uploaded_at)} · as received from the client`}
    >
      {evidence.warnings.length > 0 ? (
        <div className="mb-4 space-y-2">
          {evidence.warnings.map((w) => (
            <p key={w} className="rounded-md bg-warn-tint px-3 py-2 text-sm text-warn">
              {w}
            </p>
          ))}
        </div>
      ) : null}
      <div className="-mx-5 max-h-96 overflow-auto">
        <table className="figures w-full text-sm">
          <caption className="sr-only">Uploaded trial balance</caption>
          {header ? (
            <thead className="sticky top-0 bg-surface">
              <tr className="border-b border-line text-left text-ink-faint">
                {header.map((h, i) => (
                  <th key={`${h}-${i}`} scope="col" className="px-3 py-2 font-medium first:pl-5 last:pr-5">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
          ) : null}
          <tbody>
            {body.map((r, i) => (
              <tr key={i} className="border-b border-line-soft">
                {r.map((c, j) => (
                  <td key={j} className="px-3 py-2 break-words first:pl-5 last:pr-5">
                    {c}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <dl className="mt-4 grid gap-2 text-xs text-ink-soft sm:grid-cols-2">
        <div>
          <dt>Checked totals</dt>
          <dd className="figures font-medium text-ink">
            Dr <Amount value={evidence.total_debit} /> · Cr <Amount value={evidence.total_credit} />{" "}
            {evidence.currency}
          </dd>
        </div>
        <div>
          <dt>Chart of accounts</dt>
          <dd className="font-medium text-ink">Template {evidence.template_version}</dd>
        </div>
        <div className="sm:col-span-2">
          <dt>SHA-256 of the file</dt>
          <dd className="font-mono break-all">{evidence.content_sha256}</dd>
        </div>
      </dl>
    </Panel>
  );
}

function QueriesPanel({
  tenantId,
  queries,
  onChange,
}: {
  tenantId: string;
  queries: Query[];
  onChange: () => Promise<void>;
}) {
  const [replies, setReplies] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  if (queries.length === 0) return null;

  async function resolve(id: string) {
    const response = (replies[id] ?? "").trim();
    if (response.length < 3) {
      setError("Write a short response (at least 3 characters) before resolving.");
      return;
    }
    const res = await reviewApi.resolve(tenantId, id, response);
    if (res.ok) {
      setError(null);
      setReplies((r) => ({ ...r, [id]: "" }));
      await onChange();
    } else setError(messageFor(res.problem));
  }

  return (
    <Panel title="Questions and escalations">
      {error ? <Alert kind="error">{error}</Alert> : null}
      <ul className="space-y-4">
        {queries.map((q) => (
          <li key={q.id} className="rounded-md border border-line-soft p-4">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={q.kind === "escalation" ? "seal" : "brand"}>
                {q.kind === "escalation" ? "Escalation" : "Question to client"}
              </Badge>
              <Badge tone={q.status === "open" ? "warn" : q.status === "answered" ? "brand" : "ok"}>{q.status}</Badge>
              <span className="text-xs text-ink-faint">{formatDateTime(q.raised_at)}</span>
            </div>
            <p className="mt-2 text-sm whitespace-pre-line">{q.message}</p>
            {q.response ? (
              <p className="mt-2 rounded-md bg-paper px-3 py-2 text-sm whitespace-pre-line">{q.response}</p>
            ) : null}
            {q.status !== "resolved" ? (
              <div className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-end">
                <div className="flex-1">
                  <TextArea
                    label={q.kind === "escalation" ? "Resolution" : "Closing note"}
                    value={replies[q.id] ?? ""}
                    onChange={(e) => setReplies((r) => ({ ...r, [q.id]: e.target.value }))}
                    maxLength={2000}
                    className="min-h-16"
                  />
                </div>
                <Button type="button" variant="secondary" onClick={() => void resolve(q.id)}>
                  Resolve
                </Button>
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function DecisionPanel({
  tenantId,
  journalId,
  openQueries,
  onDone,
}: {
  tenantId: string;
  journalId: string;
  openQueries: number;
  onDone: (status: string, message: string) => Promise<void>;
}) {
  const [action, setAction] = useState<Action>("approve");
  const [text, setText] = useState("");
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const current = ACTIONS.find((a) => a.key === action) ?? ACTIONS[0];

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    const t = text.trim();
    const res =
      action === "approve"
        ? await reviewApi.approve(tenantId, journalId, t)
        : action === "reject"
          ? await reviewApi.reject(tenantId, journalId, t)
          : action === "ask"
            ? await reviewApi.askClient(tenantId, journalId, t)
            : await reviewApi.escalate(tenantId, journalId, t);
    setBusy(false);
    if (!res.ok) {
      setMessage({ kind: "error", text: messageFor(res.problem) });
      return;
    }
    setText("");
    setChecked(false);
    const status = "status" in res.data ? String(res.data.status) : "";
    const done =
      action === "approve"
        ? "Approved and posted to the ledger."
        : action === "reject"
          ? "The draft was rejected."
          : action === "ask"
            ? "Your question was sent to the client."
            : "Escalated to another reviewer.";
    await onDone(status, done);
  }

  const blocked = action === "approve" && openQueries > 0;

  return (
    <Panel title="Your decision" description="Every decision is recorded in the audit trail with your name and time.">
      <div role="tablist" aria-label="Decision" className="mb-5 flex flex-wrap gap-2">
        {ACTIONS.map((a) => (
          <button
            key={a.key}
            type="button"
            role="tab"
            aria-selected={action === a.key}
            onClick={() => {
              setAction(a.key);
              setMessage(null);
            }}
            className={`rounded-full px-3.5 py-1.5 text-sm font-medium ${
              action === a.key ? "bg-brand text-white" : "bg-surface text-ink-soft ring-1 ring-line hover:text-ink"
            }`}
          >
            {a.label}
          </button>
        ))}
      </div>
      {message ? (
        <div className="mb-4">
          <Alert kind={message.kind}>{message.text}</Alert>
        </div>
      ) : null}
      <form onSubmit={submit} className="space-y-4">
        <p className="text-sm text-ink-soft">{current.hint}</p>
        {blocked ? (
          <Alert kind="error">
            {openQueries} question(s) or escalation(s) are still open. Resolve them before approving.
          </Alert>
        ) : null}
        <TextArea
          label={current.field}
          value={text}
          onChange={(e) => setText(e.target.value)}
          required={current.required}
          minLength={current.required ? 3 : undefined}
          maxLength={action === "reject" ? 500 : 2000}
        />
        {action === "approve" ? (
          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => setChecked(e.target.checked)}
              className="mt-0.5 size-4 accent-brand"
            />
            <span>I have checked every line against the source evidence and the journal balances.</span>
          </label>
        ) : null}
        <Button
          type="submit"
          variant={action === "reject" ? "secondary" : "primary"}
          disabled={busy || blocked || (action === "approve" && !checked)}
        >
          {busy ? "Please wait..." : current.label}
        </Button>
      </form>
    </Panel>
  );
}
