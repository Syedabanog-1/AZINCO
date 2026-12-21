"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, messageFor } from "@/lib/auth/client";
import { type ClientQuestion, clientQuestionsApi } from "@/lib/review/api";
import { formatDate, formatDateTime } from "@/lib/review/format";
import { Empty, Loading, TextArea } from "@/components/review/parts";

const CLIENT_ROLES = new Set(["client_owner", "client_staff"]);
type Status = "open" | "answered" | "resolved";

/**
 * Questions from the Reviewer of Record about the client's books (BS §7.5, "ask client"). The
 * owner answers each once; staff can read them. An answer approves nothing: the reviewer decides.
 */
export function ClientQuestions() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [tab, setTab] = useState<Status>("open");
  const [items, setItems] = useState<ClientQuestion[] | null>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((res) => {
      if (cancelled) return;
      if (!res.ok) {
        if (res.problem.status === 401) router.replace("/login");
        return;
      }
      setMe(res.data);
      const first = res.data.memberships.find((m) => CLIENT_ROLES.has(m.role));
      setTenantId(first ? first.tenant_id : "");
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    if (!tenantId) return;
    let cancelled = false;
    void clientQuestionsApi.list(tenantId, tab).then((res) => {
      if (cancelled) return;
      if (res.ok) setItems(res.data.questions);
      else setError(messageFor(res.problem));
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, tab, version]);

  const workspaces = (me?.memberships ?? []).filter((m) => CLIENT_ROLES.has(m.role));
  const current = workspaces.find((w) => w.tenant_id === tenantId);
  const canAnswer = current?.permissions.includes("tenant:manage") ?? false;

  async function answer(q: ClientQuestion) {
    const text = (answers[q.id] ?? "").trim();
    if (!tenantId || text.length < 2) {
      setError("Write your answer before sending.");
      return;
    }
    setError(null);
    const res = await clientQuestionsApi.answer(tenantId, q.id, text);
    if (res.ok) {
      setNotice("Thank you. Your answer was sent to the reviewer.");
      setAnswers((a) => ({ ...a, [q.id]: "" }));
      setVersion((v) => v + 1);
    } else setError(messageFor(res.problem));
  }

  if (tenantId === null) return <Loading />;

  return (
    <div className="space-y-8">
      <PageHeader
        title="Questions from your reviewer"
        description="Your Reviewer of Record may ask about a figure or a document before approving your books. Each question is answered once."
      />
      {notice ? <Alert kind="success">{notice}</Alert> : null}
      {error ? <Alert kind="error">{error}</Alert> : null}

      {tenantId === "" ? (
        <Empty title="No client workspace">Questions appear here once your business is onboarded.</Empty>
      ) : (
        <>
          {workspaces.length > 1 ? (
            <label className="block max-w-sm">
              <span className="text-sm font-medium">Workspace</span>
              <select
                value={tenantId}
                onChange={(e) => {
                  setItems(null);
                  setTenantId(e.target.value);
                }}
                className="mt-1.5 block w-full rounded-md border border-line bg-surface px-3 py-2.5"
              >
                {workspaces.map((w) => (
                  <option key={w.tenant_id} value={w.tenant_id}>
                    {w.tenant_name}
                  </option>
                ))}
              </select>
            </label>
          ) : null}

          <div role="tablist" aria-label="Question status" className="flex gap-2">
            {(["open", "answered", "resolved"] as const).map((s) => (
              <button
                key={s}
                role="tab"
                aria-selected={tab === s}
                onClick={() => {
                  if (s === tab) return;
                  setItems(null);
                  setTab(s);
                }}
                className={`rounded-full px-3.5 py-1.5 text-sm font-medium capitalize ${
                  tab === s ? "bg-brand text-white" : "bg-surface text-ink-soft ring-1 ring-line hover:text-ink"
                }`}
              >
                {s === "open" ? "To answer" : s}
              </button>
            ))}
          </div>

          {items === null ? (
            <Loading />
          ) : items.length === 0 ? (
            <Empty title={tab === "open" ? "No questions to answer" : "Nothing here"} />
          ) : (
            <div className="space-y-4">
              {items.map((q) => (
                <Panel
                  key={q.id}
                  title={q.about ?? "Your books"}
                  description={`Asked ${formatDateTime(q.asked_at)}${q.journal_date ? ` · about ${formatDate(q.journal_date)}` : ""}`}
                  actions={<Badge tone={q.status === "open" ? "warn" : "ok"}>{q.status === "open" ? "Awaiting your answer" : q.status}</Badge>}
                >
                  <p className="text-sm whitespace-pre-line">{q.question}</p>
                  {q.answer ? (
                    <p className="mt-3 rounded-md bg-paper px-3 py-2 text-sm whitespace-pre-line">{q.answer}</p>
                  ) : null}
                  {q.status === "open" ? (
                    canAnswer ? (
                      <div className="mt-4 space-y-3">
                        <TextArea
                          label="Your answer"
                          value={answers[q.id] ?? ""}
                          onChange={(e) => setAnswers((a) => ({ ...a, [q.id]: e.target.value }))}
                          maxLength={2000}
                        />
                        <Button type="button" onClick={() => void answer(q)}>
                          Send answer
                        </Button>
                      </div>
                    ) : (
                      <p className="mt-3 text-sm text-ink-soft">The workspace owner answers questions.</p>
                    )
                  ) : null}
                </Panel>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
