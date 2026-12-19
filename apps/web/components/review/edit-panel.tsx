"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useMemo, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { Badge, Button, Panel } from "@/components/ui";
import { messageFor } from "@/lib/auth/client";
import { type Account, type EditLine, type JournalLine, reviewApi } from "@/lib/review/api";
import { fromUnits, normalise, toUnits, ZERO_UNITS } from "@/lib/review/decimal";
import { formatAmount } from "@/lib/review/format";
import { TextArea } from "./parts";

type Row = EditLine & { key: number };

function fromLines(lines: JournalLine[]): Row[] {
  return lines.map((l, i) => ({
    key: i,
    account_code: l.account_code,
    debit: l.debit,
    credit: l.credit,
    memo: l.memo,
    from_line: l.line_no,
  }));
}

/**
 * Edit a draft (HITL-04): the server creates a new draft from these lines, discards the old one
 * with the reason and links them. Lines kept from the draft keep their evidence; new lines are
 * marked as entered by the reviewer. Totals here are an exact preview; the server checks again.
 */
export function EditPanel({
  tenantId,
  journalId,
  lines,
  onCancel,
}: {
  tenantId: string;
  journalId: string;
  lines: JournalLine[];
  onCancel: () => void;
}) {
  const router = useRouter();
  const [rows, setRows] = useState<Row[]>(() => fromLines(lines));
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);

  useEffect(() => {
    let cancelled = false;
    void reviewApi.accounts(tenantId).then((r) => {
      if (!cancelled && r.ok) setAccounts(r.data.accounts);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId]);

  const preview = useMemo(() => {
    let debit = ZERO_UNITS;
    let credit = ZERO_UNITS;
    let invalid = false;
    for (const r of rows) {
      const d = toUnits(r.debit);
      const c = toUnits(r.credit);
      if (d === null || c === null) invalid = true;
      else {
        debit += d;
        credit += c;
      }
    }
    return { debit, credit, invalid, difference: debit - credit };
  }, [rows]);

  function update(key: number, patch: Partial<EditLine>) {
    setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  }

  function addLine() {
    setRows((rs) => [
      ...rs,
      { key: Math.max(-1, ...rs.map((r) => r.key)) + 1, account_code: "", debit: "", credit: "", memo: null, from_line: null },
    ]);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    const local: string[] = [];
    const body: EditLine[] = [];
    rows.forEach((r, i) => {
      const debit = normalise(r.debit);
      const credit = normalise(r.credit);
      if (!r.account_code) local.push(`Line ${i + 1}: choose an account.`);
      if (debit === null || credit === null) local.push(`Line ${i + 1}: amounts must be plain numbers with up to 4 decimals.`);
      else body.push({ ...r, debit, credit, memo: r.memo?.trim() || null });
    });
    if (rows.length < 2) local.push("A journal needs at least two lines.");
    if (local.length > 0) {
      setProblems(local);
      return;
    }
    setBusy(true);
    setProblems([]);
    const res = await reviewApi.edit(
      tenantId,
      journalId,
      reason.trim(),
      body.map(({ account_code, debit, credit, memo, from_line }) => ({ account_code, debit, credit, memo, from_line })),
    );
    setBusy(false);
    if (res.ok) router.push(`/review/${tenantId}/journals/${res.data.journal_id}`);
    else setProblems([messageFor(res.problem)]);
  }

  const balanced = !preview.invalid && preview.difference === ZERO_UNITS;

  return (
    <Panel
      title="Edit draft"
      description="Saving creates a new draft and discards this one with your reason. Nothing is posted until it is approved."
      actions={
        <Badge tone={balanced ? "ok" : "fail"} dot>
          {preview.invalid
            ? "Check amounts"
            : balanced
              ? "Balanced"
              : `Difference ${formatAmount(fromUnits(preview.difference < ZERO_UNITS ? -preview.difference : preview.difference))}`}
        </Badge>
      }
    >
      <form onSubmit={submit} className="space-y-5">
        {problems.length > 0 ? (
          <Alert kind="error">
            <ul className="list-disc space-y-1 pl-4">
              {problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </Alert>
        ) : null}
        <div className="-mx-5 overflow-x-auto">
          <table className="figures w-full text-sm">
            <caption className="sr-only">Edited journal lines</caption>
            <thead>
              <tr className="border-b border-line text-left text-ink-faint">
                <th scope="col" className="py-2 pr-2 pl-5 font-medium">Account</th>
                <th scope="col" className="px-2 py-2 font-medium">Debit</th>
                <th scope="col" className="px-2 py-2 font-medium">Credit</th>
                <th scope="col" className="px-2 py-2 font-medium">Memo</th>
                <th scope="col" className="py-2 pr-5 pl-2 font-medium">
                  <span className="sr-only">Remove</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={r.key} className="border-b border-line-soft align-top">
                  <td className="py-2 pr-2 pl-5">
                    <select
                      aria-label={`Line ${i + 1} account`}
                      value={r.account_code}
                      onChange={(e) => update(r.key, { account_code: e.target.value })}
                      className="w-64 rounded-md border border-line bg-surface px-2 py-2"
                    >
                      <option value="">Choose an account</option>
                      {accounts.map((a) => (
                        <option key={`${a.entity_id}-${a.code}`} value={a.code}>
                          {a.code} {a.name}
                        </option>
                      ))}
                    </select>
                    <span className="mt-1 block text-xs text-ink-faint">
                      {r.from_line ? `From line ${r.from_line}: evidence kept` : "New line: entered by you"}
                    </span>
                  </td>
                  <td className="px-2 py-2">
                    <input
                      aria-label={`Line ${i + 1} debit`}
                      inputMode="decimal"
                      value={toUnits(r.debit) === ZERO_UNITS ? "" : r.debit}
                      onChange={(e) => update(r.key, { debit: e.target.value })}
                      className="w-36 rounded-md border border-line bg-surface px-2 py-2 text-right"
                    />
                  </td>
                  <td className="px-2 py-2">
                    <input
                      aria-label={`Line ${i + 1} credit`}
                      inputMode="decimal"
                      value={toUnits(r.credit) === ZERO_UNITS ? "" : r.credit}
                      onChange={(e) => update(r.key, { credit: e.target.value })}
                      className="w-36 rounded-md border border-line bg-surface px-2 py-2 text-right"
                    />
                  </td>
                  <td className="px-2 py-2">
                    <input
                      aria-label={`Line ${i + 1} memo`}
                      value={r.memo ?? ""}
                      maxLength={500}
                      onChange={(e) => update(r.key, { memo: e.target.value })}
                      className="w-56 rounded-md border border-line bg-surface px-2 py-2"
                    />
                  </td>
                  <td className="py-2 pr-5 pl-2">
                    <button
                      type="button"
                      onClick={() => setRows((rs) => rs.filter((x) => x.key !== r.key))}
                      className="rounded-md px-2 py-2 text-sm text-fail hover:bg-fail-tint"
                      aria-label={`Remove line ${i + 1}`}
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
              <tr className="font-semibold">
                <td className="py-3 pr-2 pl-5">
                  Total (preview)
                </td>
                <td className="px-2 py-3 text-right">{preview.invalid ? "—" : formatAmount(fromUnits(preview.debit))}</td>
                <td className="px-2 py-3 text-right">{preview.invalid ? "—" : formatAmount(fromUnits(preview.credit))}</td>
                <td colSpan={2} />
              </tr>
            </tbody>
          </table>
        </div>
        <Button type="button" variant="secondary" onClick={addLine}>
          Add a line
        </Button>
        <TextArea
          label="Reason for the change"
          hint="Kept with the revision and shown to later reviewers."
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          required
          minLength={3}
          maxLength={500}
        />
        <div className="flex gap-3">
          <Button type="submit" disabled={busy || !balanced}>
            {busy ? "Saving..." : "Save as new draft"}
          </Button>
          <Button type="button" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      </form>
    </Panel>
  );
}
