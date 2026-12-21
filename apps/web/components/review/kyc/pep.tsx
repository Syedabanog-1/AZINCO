"use client";

import { type FormEvent, useState } from "react";
import { Field } from "@/components/auth-ui";
import { ProblemAlert, SelectField } from "@/components/kyc/shared";
import { Empty, TextArea } from "@/components/review/parts";
import { Badge, Button, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import {
  type AcceptanceDetail,
  escalationLabel,
  kycApi,
  PEP_CATEGORIES,
  PEP_LABEL,
  type PepCategory,
} from "@/lib/kyc/api";
import { formatDate } from "@/lib/review/format";

type Person = AcceptanceDetail["persons"][number];

/** Reviewer's PEP determination for each person, after checking public sources (PEP-01). */
export function ReviewPep({
  tenantId,
  persons,
  canDecide,
  onChange,
}: {
  tenantId: string;
  persons: Person[];
  canDecide: boolean;
  onChange: () => void;
}) {
  return (
    <Panel
      title={<span id="pep">Politically exposed persons</span>}
      description="The client's answer is not clearance on its own. Check public sources and record your determination."
    >
      {persons.length === 0 ? (
        <Empty title="No persons">The client has not added anyone yet.</Empty>
      ) : (
        <ul className="divide-y divide-line-soft">
          {persons.map((p) => (
            <PepRow key={p.party_id} tenantId={tenantId} person={p} canDecide={canDecide} onChange={onChange} />
          ))}
        </ul>
      )}
    </Panel>
  );
}

function PepRow({
  tenantId,
  person,
  canDecide,
  onChange,
}: {
  tenantId: string;
  person: Person;
  canDecide: boolean;
  onChange: () => void;
}) {
  const d = person.declaration;
  const r = person.determination;
  const [open, setOpen] = useState(false);
  const [category, setCategory] = useState<PepCategory>(r?.category ?? d?.category ?? "none");
  const [position, setPosition] = useState(r?.position ?? d?.position ?? "");
  const [country, setCountry] = useState(r?.country ?? d?.country ?? "");
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    const res = await kycApi.determine(tenantId, person.party_id, {
      category,
      note: note.trim(),
      ...(category !== "none" ? { position: position.trim() } : {}),
      ...(category !== "none" && country.trim() ? { country: country.trim().toUpperCase() } : {}),
    });
    if (!res.ok) return setProblem(res.problem);
    setOpen(false);
    setNote("");
    onChange();
  }

  return (
    <li className="py-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="font-medium">{person.full_name}</p>
          <p className="text-sm text-ink-soft">
            Client says: {d ? `${PEP_LABEL[d.category]}${d.position ? ` — ${d.position}` : ""}` : "not answered yet"}
          </p>
          <p className="text-sm">
            Your determination:{" "}
            {r ? (
              <>
                {PEP_LABEL[r.category]}
                {r.position ? ` — ${r.position}` : ""} ({formatDate(r.determined_at)})
              </>
            ) : (
              <span className="text-warn">not made</span>
            )}
          </p>
          {r?.risk_escalation ? (
            <div className="mt-1"><Badge tone="warn">{escalationLabel(r.risk_escalation)}</Badge></div>
          ) : null}
        </div>
        {canDecide && d ? (
          <Button size="sm" variant="secondary" onClick={() => setOpen((o) => !o)}>
            {r ? "Change determination" : "Record determination"}
          </Button>
        ) : null}
      </div>
      {open ? (
        <form onSubmit={(e) => void save(e)} className="mt-3 grid gap-3 rounded-md border border-line bg-paper p-4 sm:grid-cols-3">
          <SelectField label="Determination" value={category} onChange={(e) => setCategory(e.target.value as PepCategory)}>
            {PEP_CATEGORIES.map((c) => (
              <option key={c} value={c}>{PEP_LABEL[c]}</option>
            ))}
          </SelectField>
          {category !== "none" ? (
            <>
              <Field label="Position" required value={position} maxLength={200} onChange={(e) => setPosition(e.target.value)} />
              <Field label="Country" maxLength={2} placeholder="PK" value={country} onChange={(e) => setCountry(e.target.value)} />
            </>
          ) : null}
          <div className="sm:col-span-3">
            <TextArea
              label="Sources checked"
              required
              minLength={10}
              maxLength={2000}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              hint="For example: official government directory, election commission lists, news archives (with dates)."
            />
          </div>
          <div className="sm:col-span-3 space-y-2">
            <ProblemAlert problem={problem} />
            <Button type="submit" size="sm">Save determination</Button>
          </div>
        </form>
      ) : null}
    </li>
  );
}
