"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { ProblemAlert, SelectField } from "@/components/kyc/shared";
import { BackLink, Empty, Loading } from "@/components/review/parts";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, type Problem } from "@/lib/auth/client";
import type { Service } from "@/lib/engagement/api";
import {
  formatMoney,
  STATE_TONE,
  type TaskInput,
  type TaskList,
  type TaskListItem,
  taskProblems,
  tasksApi,
  type Viewer,
} from "@/lib/tasks/api";
import { formatDate } from "@/lib/review/format";

const SERVICE_LABEL: Record<Service, string> = {
  bookkeeping: "Bookkeeping",
  bank_reconciliation: "Bank reconciliation",
  management_reports: "Management reports",
  financial_statements: "Financial statements",
  payroll_records: "Payroll records",
  sales_tax_records: "Sales tax, VAT or GST records",
  income_tax_records: "Income tax records",
};

/** Tasks of one client: the client's own list (with "New task"), a reviewer's or an admin's view. */
export function TasksPage({ viewer, tenantId: given }: { viewer: Viewer; tenantId?: string }) {
  const router = useRouter();
  const [tenantId, setTenantId] = useState<string | null>(given ?? null);
  const [canCreate, setCanCreate] = useState(false);
  const [data, setData] = useState<TaskList | null>(null);
  const [clientName, setClientName] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((res) => {
      if (cancelled) return;
      if (!res.ok) {
        if (res.problem.status === 401) router.replace("/login");
        return;
      }
      const tid =
        given ??
        res.data.memberships.find((m) => m.permissions.includes("task:read"))?.tenant_id ??
        "";
      setTenantId(tid);
      const m = res.data.memberships.find((x) => x.tenant_id === tid);
      setCanCreate(viewer === "client" && Boolean(m?.permissions.includes("task:create")));
    });
    return () => {
      cancelled = true;
    };
  }, [router, given, viewer]);

  useEffect(() => {
    if (!tenantId) return;
    let cancelled = false;
    if (viewer === "admin") {
      void tasksApi.adminList(tenantId).then((res) => {
        if (cancelled) return;
        if (res.ok) {
          setData({ engagement: null, tasks: res.data.tasks });
          setClientName(res.data.client.name);
        } else setProblem(res.problem);
      });
    } else {
      void tasksApi.list(tenantId).then((res) => {
        if (cancelled) return;
        if (res.ok) setData(res.data);
        else setProblem(res.problem);
      });
    }
    return () => {
      cancelled = true;
    };
  }, [tenantId, viewer]);

  if (tenantId === "") return <Empty title="No client workspace">Start onboarding first.</Empty>;
  if (!tenantId || (!data && !problem)) return <Loading />;
  const base =
    viewer === "admin" ? `/admin/clients/${tenantId}/tasks` : viewer === "staff" ? `/review/${tenantId}/tasks` : "/tasks";

  return (
    <div className="space-y-8">
      {viewer === "admin" ? <BackLink href={`/admin/clients/${tenantId}/engagement`}>Client engagement</BackLink> : null}
      {viewer === "staff" ? <BackLink href={`/review/${tenantId}`}>Review queue</BackLink> : null}
      <PageHeader
        title={clientName ? `Tasks · ${clientName}` : "Tasks"}
        description="Each piece of work is a task with its own scope, document checklist and quote. Work starts after the advance, or once confirmed under pay on completion (Base Standard 4.3, 5.1)."
      />
      <ProblemAlert problem={problem} />
      {data && viewer === "client" && !data.engagement ? (
        <Alert kind="info">Tasks can be created once your engagement letter is in force.</Alert>
      ) : null}
      {data && canCreate && data.engagement ? (
        <NewTask tenantId={tenantId} engagement={data.engagement} onCreated={(id) => router.push(`/tasks/${id}`)} />
      ) : null}
      {data ? <TaskTable tasks={data.tasks} base={base} /> : null}
    </div>
  );
}

function TaskTable({ tasks, base }: { tasks: TaskListItem[]; base: string }) {
  if (tasks.length === 0) return <Empty title="No tasks yet" />;
  return (
    <Panel>
      <table className="w-full text-sm">
        <thead className="text-left text-ink-soft">
          <tr>
            <th className="pb-2 font-medium">Task</th>
            <th className="pb-2 font-medium">Period</th>
            <th className="pb-2 font-medium">Status</th>
            <th className="pb-2 font-medium">Documents</th>
            <th className="pb-2 text-right font-medium">Quote</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line-soft">
          {tasks.map((t) => (
            <tr key={t.id}>
              <td className="py-2.5">
                <Link href={`${base}/${t.id}`} className="font-medium text-brand hover:underline">
                  {t.title}
                </Link>
                <span className="block text-xs text-ink-soft">{t.services.map((s) => SERVICE_LABEL[s]).join(" · ")}</span>
              </td>
              <td className="py-2.5">
                {formatDate(t.period_start)} – {formatDate(t.period_end)}
              </td>
              <td className="py-2.5">
                <Badge tone={STATE_TONE[t.state]} dot>
                  {t.state_label}
                </Badge>
              </td>
              <td className="py-2.5">{t.required_missing === 0 ? "Complete" : `${t.required_missing} required needed`}</td>
              <td className="py-2.5 text-right font-mono">
                {t.quote ? `${formatMoney(t.quote.subtotal, "")}`.trim() : "—"}
                {t.quote ? <span className="block font-sans text-xs text-ink-soft">{t.quote.status === "issued" ? "Open" : "Accepted"}</span> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

function NewTask({
  tenantId,
  engagement,
  onCreated,
}: {
  tenantId: string;
  engagement: NonNullable<TaskList["engagement"]>;
  onCreated: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [f, setF] = useState<TaskInput>({
    title: "",
    services: [...engagement.services],
    period_start: "",
    period_end: "",
    deadline: null,
    priority: "normal",
  });
  const [hints, setHints] = useState<string[]>([]);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const p = taskProblems(f, engagement);
    setHints(p);
    if (p.length) return;
    setBusy(true);
    const res = await tasksApi.create(tenantId, f);
    setBusy(false);
    if (res.ok) onCreated(res.data.task.id);
    else setProblem(res.problem);
  }

  if (!open) {
    return (
      <div>
        <Button onClick={() => setOpen(true)}>New task</Button>
      </div>
    );
  }
  return (
    <Panel
      title="New task"
      description={`Under your engagement: ${engagement.delivery_mode_title} · ${engagement.payment_model_title} · ${formatDate(engagement.period_start)} to ${formatDate(engagement.period_end)}.`}
    >
      <form onSubmit={submit} className="space-y-4">
        <Field label="Title" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="For example: July 2026 bookkeeping" />
        <fieldset>
          <legend className="text-sm font-medium">Services</legend>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            {engagement.services.map((s) => (
              <label key={s} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={f.services.includes(s)}
                  onChange={(e) =>
                    setF({ ...f, services: e.target.checked ? [...f.services, s] : f.services.filter((x) => x !== s) })
                  }
                />
                {SERVICE_LABEL[s]}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Period from" type="date" value={f.period_start} onChange={(e) => setF({ ...f, period_start: e.target.value })} />
          <Field label="Period to" type="date" value={f.period_end} onChange={(e) => setF({ ...f, period_end: e.target.value })} />
          <Field label="Deadline (optional)" type="date" value={f.deadline ?? ""} onChange={(e) => setF({ ...f, deadline: e.target.value || null })} />
        </div>
        <SelectField label="Priority" value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value as TaskInput["priority"] })}>
          <option value="normal">Normal</option>
          <option value="rush">Rush (a rush fee may apply)</option>
        </SelectField>
        {hints.length ? (
          <Alert kind="error">
            <ul className="list-disc pl-5">
              {hints.map((h) => (
                <li key={h}>{h}</li>
              ))}
            </ul>
          </Alert>
        ) : null}
        <ProblemAlert problem={problem} />
        <div className="flex gap-2">
          <Button type="submit" disabled={busy}>
            {busy ? "Creating…" : "Create task"}
          </Button>
          <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
            Cancel
          </Button>
        </div>
      </form>
    </Panel>
  );
}
