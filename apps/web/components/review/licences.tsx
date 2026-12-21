"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { messageFor } from "@/lib/auth/client";
import { type Licence, reviewApi } from "@/lib/review/api";
import { formatDate, formatDateTime } from "@/lib/review/format";
import { BackLink, Empty, Loading } from "./parts";

const STATUS_TONE = { pending: "warn", verified: "ok", revoked: "fail" } as const;

export function MyLicences() {
  const router = useRouter();
  const [items, setItems] = useState<Licence[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({
    professional_body: "",
    licence_number: "",
    jurisdiction: "PK",
    valid_from: "",
    valid_until: "",
  });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const load = useCallback(async () => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void reviewApi.myLicences().then((res) => {
      if (cancelled) return;
      if (res.ok) setItems(res.data.licences);
      else if (res.problem.status === 401) router.replace("/login");
      else setError(messageFor(res.problem));
    });
    return () => {
      cancelled = true;
    };
  }, [router, version]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    const res = await reviewApi.addLicence({
      ...form,
      professional_body: form.professional_body.trim(),
      licence_number: form.licence_number.trim(),
      valid_until: form.valid_until || null,
    });
    setBusy(false);
    if (res.ok) {
      setNotice("Recorded. A compliance officer will verify it with the professional body before you can approve.");
      setForm((f) => ({ ...f, licence_number: "", valid_from: "", valid_until: "" }));
      await load();
    } else setError(messageFor(res.problem));
  }

  return (
    <div className="space-y-8">
      <div className="space-y-4">
        <BackLink href="/review">Review queue</BackLink>
        <PageHeader
          title="My professional licences"
          description="Approvals record your licence for the client's jurisdiction (Base Standard §8.7). A licence counts once a compliance officer has verified it."
        />
      </div>

      {error ? <Alert kind="error">{error}</Alert> : null}
      {notice ? <Alert kind="success">{notice}</Alert> : null}

      {items === null ? (
        <Loading />
      ) : items.length === 0 ? (
        <Empty title="No licences recorded">Add your licence below.</Empty>
      ) : (
        <Panel title="Recorded licences">
          <ul className="divide-y divide-line-soft text-sm">
            {items.map((l) => (
              <li key={l.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
                <div>
                  <p className="font-medium">
                    {l.professional_body} · {l.licence_number}
                  </p>
                  <p className="text-ink-soft">
                    {l.jurisdiction} · valid from {formatDate(l.valid_from)}
                    {l.valid_until ? ` to ${formatDate(l.valid_until)}` : ""}
                  </p>
                  {l.decision_note ? (
                    <p className="mt-1 text-xs text-ink-faint">
                      {l.verified_at ? `${formatDateTime(l.verified_at)}: ` : ""}
                      {l.decision_note}
                    </p>
                  ) : null}
                </div>
                <div className="flex gap-2">
                  <Badge tone={STATUS_TONE[l.status]}>{l.status}</Badge>
                  {l.status === "verified" ? (
                    <Badge tone={l.usable_for_approval ? "ok" : "warn"}>
                      {l.usable_for_approval ? "Can approve" : "Not valid today"}
                    </Badge>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      <Panel title="Add a licence" description="Enter it exactly as the professional body issued it.">
        <form onSubmit={submit} className="grid gap-4 sm:grid-cols-2">
          <Field
            label="Professional body"
            name="body"
            required
            minLength={2}
            maxLength={120}
            value={form.professional_body}
            onChange={(e) => setForm({ ...form, professional_body: e.target.value })}
          />
          <Field
            label="Licence or membership number"
            name="number"
            required
            maxLength={80}
            value={form.licence_number}
            onChange={(e) => setForm({ ...form, licence_number: e.target.value })}
          />
          <label className="block">
            <span className="text-sm font-medium">Jurisdiction</span>
            <select
              name="jurisdiction"
              value={form.jurisdiction}
              onChange={(e) => setForm({ ...form, jurisdiction: e.target.value })}
              className="mt-1.5 block w-full rounded-md border border-line bg-surface px-3 py-2.5 text-[15px]"
            >
              <option value="PK">Pakistan (PK)</option>
              <option value="GB">United Kingdom (GB)</option>
              <option value="US">United States (US)</option>
              <option value="CA">Canada (CA)</option>
              <option value="AU">Australia (AU)</option>
            </select>
          </label>
          <div className="grid grid-cols-2 gap-4">
            <Field
              label="Valid from"
              name="valid_from"
              type="date"
              required
              value={form.valid_from}
              onChange={(e) => setForm({ ...form, valid_from: e.target.value })}
            />
            <Field
              label="Valid until"
              name="valid_until"
              type="date"
              hint="Leave empty if it does not expire."
              value={form.valid_until}
              onChange={(e) => setForm({ ...form, valid_until: e.target.value })}
            />
          </div>
          <div className="sm:col-span-2">
            <Button type="submit" disabled={busy}>
              {busy ? "Saving..." : "Record licence"}
            </Button>
          </div>
        </form>
      </Panel>
    </div>
  );
}
