"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { ItemStatusBadge, ProblemAlert, SectionNav, SelectField } from "@/components/kyc/shared";
import { Empty, Loading } from "@/components/review/parts";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, type Problem } from "@/lib/auth/client";
import { uploadDocument } from "@/lib/documents/upload";
import {
  CLIENT_TYPE_LABEL,
  CLIENT_TYPES,
  type ChecklistItem,
  type ChecklistResponse,
  type ClientType,
  DECLARED_ROLES,
  type DeclaredRole,
  type FactValue,
  kycApi,
  PEP_CATEGORIES,
  PEP_LABEL,
  type Party,
  type PartyInput,
  partyProblems,
  type PepCategory,
  type PepDeclaration,
  REQUIREMENT_LABEL,
  ROLE_LABEL,
  ROLES_FOR_TYPE,
} from "@/lib/kyc/api";
import { formatDate } from "@/lib/review/format";

const EMPTY_PARTY: PartyInput = {
  party_kind: "person",
  full_name: "",
  roles: [],
  ownership_percent: null,
  has_control: false,
  nationality: null,
};

const STATUS_TEXT = {
  pending: { label: "Awaiting review", tone: "warn" },
  accepted: { label: "Accepted", tone: "ok" },
  not_accepted: { label: "Not accepted", tone: "fail" },
} as const;

/**
 * Client side of KYC (BS §9.6; ADR-0021, ADR-0024): the people and organisations behind the
 * business, the document list for its country and type, uploads for each document, and PEP
 * declarations. A Reviewer of Record checks everything and decides on acceptance; the client sees
 * only the outcome.
 */
export function ClientKyc() {
  const router = useRouter();
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [canManage, setCanManage] = useState(false);
  const [parties, setParties] = useState<Party[] | null>(null);
  const [checklist, setChecklist] = useState<ChecklistResponse | null>(null);
  const [pep, setPep] = useState<{ party_id: string; full_name: string; declaration: PepDeclaration | null }[]>([]);
  const [status, setStatus] = useState<keyof typeof STATUS_TEXT | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((res) => {
      if (cancelled) return;
      if (!res.ok) {
        if (res.problem.status === 401) router.replace("/login");
        return;
      }
      const own = res.data.memberships.find((m) => m.permissions.includes("tenant:manage"));
      const any = own ?? res.data.memberships.find((m) => m.permissions.includes("tenant:read"));
      setTenantId(any ? any.tenant_id : "");
      setCanManage(Boolean(own));
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    if (!tenantId) return;
    let cancelled = false;
    void Promise.all([
      kycApi.parties(tenantId),
      kycApi.checklist(tenantId),
      kycApi.pep(tenantId),
      kycApi.acceptanceStatus(tenantId),
    ]).then(([p, c, d, a]) => {
      if (cancelled) return;
      if (p.ok) setParties(p.data.parties);
      else setProblem(p.problem);
      if (c.ok) setChecklist(c.data);
      if (d.ok) setPep(d.data.persons);
      if (a.ok) setStatus(a.data.status);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, version]);

  if (tenantId === "") {
    return <Empty title="No client workspace">Start onboarding first; the KYC steps follow it.</Empty>;
  }
  if (!tenantId || parties === null) return <Loading />;
  const cl = checklist?.checklist ?? null;

  return (
    <div className="space-y-8">
      <PageHeader
        title="Identity and acceptance"
        description="Before any work starts, a Reviewer of Record checks who is behind the business and the documents that prove it."
        status={
          status ? (
            <Badge tone={STATUS_TEXT[status].tone} dot>
              {STATUS_TEXT[status].label}
            </Badge>
          ) : null
        }
      />
      <SectionNav
        items={[
          { id: "parties", label: "1. People and owners" },
          { id: "documents", label: "2. Documents" },
          { id: "pep", label: "3. Public positions" },
        ]}
      />
      <ProblemAlert problem={problem} />
      {!canManage ? <Alert kind="info">You can view this page; the account owner makes changes.</Alert> : null}

      <PartiesPanel
        tenantId={tenantId}
        parties={parties}
        clientType={cl?.client_type ?? null}
        canManage={canManage}
        onChange={reload}
      />
      <DocumentsPanel tenantId={tenantId} data={checklist} canManage={canManage} onChange={reload} />
      <PepPanel tenantId={tenantId} persons={pep} canManage={canManage} onChange={reload} />
    </div>
  );
}

// ----------------------------------------------------------------------------- parties
function PartiesPanel({
  tenantId,
  parties,
  clientType,
  canManage,
  onChange,
}: {
  tenantId: string;
  parties: Party[];
  clientType: ClientType | null;
  canManage: boolean;
  onChange: () => void;
}) {
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const [form, setForm] = useState<PartyInput>(EMPTY_PARTY);
  const [problems, setProblems] = useState<string[]>([]);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);
  const roles: readonly DeclaredRole[] = clientType ? ROLES_FOR_TYPE[clientType] : DECLARED_ROLES;

  function open(p: Party | null) {
    setProblem(null);
    setProblems([]);
    setEditing(p ? p.id : "new");
    setForm(
      p
        ? {
            party_kind: p.party_kind,
            full_name: p.full_name,
            roles: p.roles,
            ownership_percent: p.ownership_percent,
            has_control: p.has_control,
            nationality: p.nationality,
          }
        : EMPTY_PARTY,
    );
  }

  async function save(e: FormEvent) {
    e.preventDefault();
    const body: PartyInput = {
      ...form,
      full_name: form.full_name.trim(),
      ownership_percent: form.ownership_percent?.trim() ? form.ownership_percent.trim() : null,
      nationality: form.nationality?.trim() ? form.nationality.trim().toUpperCase() : null,
    };
    const found = partyProblems(body, clientType);
    setProblems(found);
    if (found.length) return;
    setBusy(true);
    const target = editing;
    if (target === null) return;
    const res =
      target === "new" ? await kycApi.addParty(tenantId, body) : await kycApi.updateParty(tenantId, target, body);
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    setEditing(null);
    onChange();
  }

  async function remove(p: Party) {
    if (!window.confirm(`Remove ${p.full_name}? The record is kept; the document list must be generated again.`)) return;
    const res = await kycApi.removeParty(tenantId, p.id);
    if (!res.ok) return setProblem(res.problem);
    onChange();
  }

  return (
    <Panel
      title={<span id="parties">1. People and owners</span>}
      description="Everyone who owns, controls or signs for the business. Owners' identity is checked from their share and control."
      actions={
        canManage && editing === null ? (
          <Button size="sm" onClick={() => open(null)}>
            Add a person or organisation
          </Button>
        ) : null
      }
    >
      <div className="space-y-4">
        <ProblemAlert problem={problem} />
        {parties.length === 0 ? (
          <Empty title="Nobody added yet">Add the proprietor, partners, directors, shareholders and signatories.</Empty>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <caption className="sr-only">People and organisations behind the business</caption>
              <thead>
                <tr className="border-b border-line text-left text-ink-faint">
                  <th scope="col" className="py-2 pr-3 font-medium">Name</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Roles</th>
                  <th scope="col" className="py-2 pr-3 text-right font-medium">Ownership</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Control</th>
                  <th scope="col" className="py-2 font-medium"><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {parties.map((p) => (
                  <tr key={p.id} className="border-b border-line-soft last:border-0">
                    <td className="py-2.5 pr-3">
                      <span className="font-medium">{p.full_name}</span>
                      {p.party_kind === "organisation" ? (
                        <span className="ml-2"><Badge>Organisation</Badge></span>
                      ) : null}
                    </td>
                    <td className="py-2.5 pr-3">{p.roles.map((r) => ROLE_LABEL[r]).join(", ")}</td>
                    <td className="py-2.5 pr-3 text-right tabular-nums">
                      {p.ownership_percent !== null ? `${p.ownership_percent}%` : "—"}
                    </td>
                    <td className="py-2.5 pr-3">{p.has_control ? "Yes" : "—"}</td>
                    <td className="py-2.5 text-right whitespace-nowrap">
                      {canManage ? (
                        <>
                          <Button variant="ghost" size="sm" onClick={() => open(p)}>Edit</Button>
                          <Button variant="ghost" size="sm" onClick={() => void remove(p)}>Remove</Button>
                        </>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {editing !== null ? (
          <form onSubmit={(e) => void save(e)} className="space-y-4 rounded-md border border-line bg-paper p-4">
            <h3 className="font-sans text-sm font-semibold">{editing === "new" ? "Add" : "Edit"}</h3>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field
                label="Full legal name"
                value={form.full_name}
                onChange={(e) => setForm({ ...form, full_name: e.target.value })}
                required
                maxLength={200}
              />
              <SelectField
                label="Kind"
                value={form.party_kind}
                disabled={editing !== "new"}
                onChange={(e) => setForm({ ...form, party_kind: e.target.value as PartyInput["party_kind"] })}
                hint={editing !== "new" ? "Fixed after adding; remove and add again to change it." : undefined}
              >
                <option value="person">Person</option>
                <option value="organisation">Organisation (company, firm or trust)</option>
              </SelectField>
            </div>
            <fieldset>
              <legend className="text-sm font-medium">Roles</legend>
              <div className="mt-2 flex flex-wrap gap-x-5 gap-y-2">
                {roles.map((r) => (
                  <label key={r} className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={form.roles.includes(r)}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          roles: e.target.checked ? [...form.roles, r] : form.roles.filter((x) => x !== r),
                        })
                      }
                    />
                    {ROLE_LABEL[r]}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="grid gap-4 sm:grid-cols-3">
              <Field
                label="Ownership (%)"
                inputMode="decimal"
                placeholder="e.g. 40"
                value={form.ownership_percent ?? ""}
                onChange={(e) => setForm({ ...form, ownership_percent: e.target.value })}
                hint="Owners only. Include indirect holdings."
              />
              <Field
                label="Nationality"
                placeholder="PK"
                maxLength={2}
                value={form.nationality ?? ""}
                onChange={(e) => setForm({ ...form, nationality: e.target.value })}
                hint="Two-letter country code."
              />
              <label className="flex items-center gap-2 self-end pb-3 text-sm">
                <input
                  type="checkbox"
                  checked={form.has_control}
                  disabled={form.party_kind === "organisation"}
                  onChange={(e) => setForm({ ...form, has_control: e.target.checked })}
                />
                Controls the business in another way
              </label>
            </div>
            {problems.length ? (
              <Alert kind="error">
                <ul className="list-disc pl-5">
                  {problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </Alert>
            ) : null}
            <div className="flex gap-2">
              <Button type="submit" disabled={busy}>{busy ? "Saving" : "Save"}</Button>
              <Button type="button" variant="secondary" onClick={() => setEditing(null)}>Cancel</Button>
            </div>
          </form>
        ) : null}
      </div>
    </Panel>
  );
}

// ----------------------------------------------------------------------------- documents
function factValue(v: string): FactValue | undefined {
  if (v === "yes") return true;
  if (v === "no") return false;
  if (v === "pending") return "pending";
  return undefined;
}

function DocumentsPanel({
  tenantId,
  data,
  canManage,
  onChange,
}: {
  tenantId: string;
  data: ChecklistResponse | null;
  canManage: boolean;
  onChange: () => void;
}) {
  const cl = data?.checklist ?? null;
  const [clientType, setClientType] = useState<string>(cl?.client_type ?? "");
  const [income, setIncome] = useState("");
  const [sales, setSales] = useState("");
  const [firm, setFirm] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  async function generate(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    const facts: Record<string, FactValue> = {};
    const i = factValue(income);
    const s = factValue(sales);
    const f = factValue(firm);
    if (i !== undefined) facts.income_tax_registered = i;
    if (s !== undefined) facts.sales_tax_registered = s;
    if (f !== undefined && typeof f === "boolean") facts.firm_registered = f;
    const res = await kycApi.generate(tenantId, {
      ...(clientType ? { client_type: clientType as ClientType } : {}),
      facts,
    });
    setBusy(false);
    if (!res.ok) return setProblem(res.problem);
    onChange();
  }

  const needsGenerate = !cl || cl.stale;
  return (
    <Panel
      title={<span id="documents">2. Documents</span>}
      description="The list is made from your country, business type and the people you added."
    >
      <div className="space-y-5">
        {cl?.stale ? (
          <Alert kind="info">People or owners changed since this list was made. Make the list again.</Alert>
        ) : null}
        {canManage && needsGenerate ? (
          <form onSubmit={(e) => void generate(e)} className="space-y-4 rounded-md border border-line bg-paper p-4">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <SelectField label="Type of client" value={clientType} onChange={(e) => setClientType(e.target.value)}>
                <option value="">From my business profile</option>
                {CLIENT_TYPES.map((c) => (
                  <option key={c} value={c}>{CLIENT_TYPE_LABEL[c]}</option>
                ))}
              </SelectField>
              <SelectField label="Registered for income tax?" value={income} onChange={(e) => setIncome(e.target.value)}>
                <option value="">Not answered</option>
                <option value="yes">Yes</option>
                <option value="no">No</option>
                <option value="pending">Applied, not yet registered</option>
              </SelectField>
              <SelectField label="Registered for sales tax / VAT?" value={sales} onChange={(e) => setSales(e.target.value)}>
                <option value="">From my business profile</option>
                <option value="yes">Yes</option>
                <option value="no">No</option>
                <option value="pending">Applied, not yet registered</option>
              </SelectField>
              {clientType === "partnership" || cl?.client_type === "partnership" ? (
                <SelectField label="Firm registered with the Registrar?" value={firm} onChange={(e) => setFirm(e.target.value)}>
                  <option value="">Not answered</option>
                  <option value="yes">Yes</option>
                  <option value="no">No</option>
                </SelectField>
              ) : null}
            </div>
            <ProblemAlert problem={problem} />
            <Button type="submit" disabled={busy}>{busy ? "Preparing" : cl ? "Make the list again" : "Make my document list"}</Button>
          </form>
        ) : null}

        {!cl ? null : (
          <>
            <p className="text-sm text-ink-soft">
              {CLIENT_TYPE_LABEL[cl.client_type]} · {cl.jurisdiction} · prepared {formatDate(cl.generated_at)}.{" "}
              {cl.summary.outstanding_required
                ? `${cl.summary.outstanding_required} required document(s) still needed.`
                : "Every required document is in."}
            </p>
            <ul className="divide-y divide-line-soft rounded-md border border-line">
              {cl.items.map((it) => (
                <DocumentRow key={it.id} tenantId={tenantId} item={it} canUpload={canManage && !cl.stale} onChange={onChange} />
              ))}
            </ul>
          </>
        )}
      </div>
    </Panel>
  );
}

function DocumentRow({
  tenantId,
  item,
  canUpload,
  onChange,
}: {
  tenantId: string;
  item: ChecklistItem;
  canUpload: boolean;
  onChange: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const open = ["missing", "rejected", "submitted"].includes(item.status);

  async function upload(file: File) {
    setError(null);
    setProgress(0);
    const up = await uploadDocument(tenantId, file, "kyc", setProgress);
    if (!up.ok) {
      setProgress(null);
      return setError(up.problem.detail ?? up.problem.title);
    }
    const res = await kycApi.attach(tenantId, item.id, up.data.id);
    setProgress(null);
    if (!res.ok) return setError(res.problem.detail ?? res.problem.title);
    onChange();
  }

  return (
    <li className="flex flex-wrap items-start justify-between gap-3 px-4 py-3">
      <div className="min-w-0 max-w-xl">
        <p className="font-medium">
          {item.title}
          {item.party ? <span className="text-ink-soft"> — {item.party.full_name}</span> : null}
        </p>
        <p className="mt-0.5 text-xs text-ink-soft">
          {REQUIREMENT_LABEL[item.requirement_state]}
          {item.accepted_forms.length ? ` · Accepted: ${item.accepted_forms.join("; ")}` : ""}
          {item.recency === "registry_extract" || item.recency === "proof_of_address"
            ? " · Issued within the last 90 days"
            : item.recency === "identity"
              ? " · Must not be expired"
              : ""}
        </p>
        {item.status === "rejected" && item.decision_note ? (
          <p className="mt-1 text-xs text-fail">Reviewer: {item.decision_note}</p>
        ) : null}
        {error ? <p className="mt-1 text-xs text-fail" role="alert">{error}</p> : null}
      </div>
      <div className="flex items-center gap-3">
        <ItemStatusBadge status={item.status} />
        {canUpload && open && item.requirement_state !== "not_applicable" ? (
          <>
            <input
              ref={input}
              type="file"
              className="sr-only"
              aria-label={`Upload ${item.title}`}
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (f) void upload(f);
              }}
            />
            <Button
              size="sm"
              variant="secondary"
              disabled={progress !== null}
              onClick={() => input.current?.click()}
            >
              {progress !== null
                ? `Uploading ${Math.round(progress * 100)}%`
                : item.status === "missing"
                  ? "Upload"
                  : "Replace"}
            </Button>
          </>
        ) : null}
      </div>
    </li>
  );
}

// ----------------------------------------------------------------------------- PEP
function PepPanel({
  tenantId,
  persons,
  canManage,
  onChange,
}: {
  tenantId: string;
  persons: { party_id: string; full_name: string; declaration: PepDeclaration | null }[];
  canManage: boolean;
  onChange: () => void;
}) {
  return (
    <Panel
      title={<span id="pep">3. Public positions</span>}
      description="For each person: do they hold, or are they close to someone who holds, a prominent public position? This is a standard question for every client."
    >
      {persons.length === 0 ? (
        <Empty title="No persons yet">Add the people behind the business first.</Empty>
      ) : (
        <ul className="divide-y divide-line-soft">
          {persons.map((p) => (
            <PepRow key={p.party_id} tenantId={tenantId} person={p} canManage={canManage} onChange={onChange} />
          ))}
        </ul>
      )}
    </Panel>
  );
}

function PepRow({
  tenantId,
  person,
  canManage,
  onChange,
}: {
  tenantId: string;
  person: { party_id: string; full_name: string; declaration: PepDeclaration | null };
  canManage: boolean;
  onChange: () => void;
}) {
  const d = person.declaration;
  const [editing, setEditing] = useState(d === null);
  const [category, setCategory] = useState<PepCategory>(d?.category ?? "none");
  const [position, setPosition] = useState(d?.position ?? "");
  const [country, setCountry] = useState(d?.country ?? "");
  const [problem, setProblem] = useState<Problem | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    const res = await kycApi.declare(tenantId, person.party_id, {
      category,
      ...(category !== "none" ? { position: position.trim() } : {}),
      ...(category !== "none" && country.trim() ? { country: country.trim().toUpperCase() } : {}),
    });
    if (!res.ok) return setProblem(res.problem);
    setEditing(false);
    onChange();
  }

  return (
    <li className="py-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="font-medium">{person.full_name}</p>
          <p className="text-sm text-ink-soft">
            {d ? `${PEP_LABEL[d.category]}${d.position ? ` — ${d.position}` : ""}` : "Not answered yet"}
          </p>
        </div>
        {canManage && !editing ? (
          <Button size="sm" variant="secondary" onClick={() => setEditing(true)}>Change answer</Button>
        ) : null}
      </div>
      {canManage && editing ? (
        <form onSubmit={(e) => void save(e)} className="mt-3 grid gap-3 sm:grid-cols-3">
          <SelectField label="Answer" value={category} onChange={(e) => setCategory(e.target.value as PepCategory)}>
            {PEP_CATEGORIES.map((c) => (
              <option key={c} value={c}>{PEP_LABEL[c]}</option>
            ))}
          </SelectField>
          {category !== "none" ? (
            <>
              <Field label="Position held" value={position} required maxLength={200} onChange={(e) => setPosition(e.target.value)} />
              <Field label="Country" placeholder="PK" maxLength={2} value={country} onChange={(e) => setCountry(e.target.value)} />
            </>
          ) : null}
          <div className="sm:col-span-3">
            <ProblemAlert problem={problem} />
            <Button type="submit" size="sm" className="mt-2">Save answer</Button>
          </div>
        </form>
      ) : null}
    </li>
  );
}
