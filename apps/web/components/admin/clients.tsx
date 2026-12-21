"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ProblemAlert } from "@/components/kyc/shared";
import { Empty, Loading } from "@/components/review/parts";
import { Badge, PageHeader, Panel } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import { engagementApi, type PlatformClient } from "@/lib/engagement/api";
import { formatDate } from "@/lib/review/format";

const ACCEPTANCE = {
  pending: { label: "Checks in progress", tone: "warn" },
  accepted: { label: "Accepted", tone: "ok" },
  not_accepted: { label: "Not accepted", tone: "fail" },
} as const;
const ENGAGEMENT = {
  none: { label: "No letter", tone: "neutral" },
  issued: { label: "Letter offered", tone: "brand" },
  accepted: { label: "Engagement in force", tone: "ok" },
} as const;

/** Platform administrators: every client, its acceptance and its engagement (ADR-0025). */
export function PlatformClients() {
  const router = useRouter();
  const [clients, setClients] = useState<PlatformClient[] | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);

  useEffect(() => {
    let cancelled = false;
    void engagementApi.clients().then((res) => {
      if (cancelled) return;
      if (res.ok) setClients(res.data.clients);
      else if (res.problem.status === 401) router.replace("/login");
      else setProblem(res.problem);
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  return (
    <div className="space-y-8">
      <PageHeader
        title="Clients and engagements"
        description="Issue the engagement letter once a reviewer has accepted the client. The letter sets the services, period, delivery mode and payment model (Base Standard 9.1, 9.3)."
      />
      <ProblemAlert problem={problem} />
      {clients === null && !problem ? <Loading /> : null}
      {clients && clients.length === 0 ? <Empty title="No clients yet" /> : null}
      {clients && clients.length > 0 ? (
        <Panel>
          <table className="w-full text-sm">
            <thead className="text-left text-ink-soft">
              <tr>
                <th className="pb-2 font-medium">Client</th>
                <th className="pb-2 font-medium">Jurisdiction</th>
                <th className="pb-2 font-medium">Since</th>
                <th className="pb-2 font-medium">Acceptance</th>
                <th className="pb-2 font-medium">Engagement</th>
                <th className="pb-2" />
              </tr>
            </thead>
            <tbody className="divide-y divide-line-soft">
              {clients.map((c) => (
                <tr key={c.tenant_id}>
                  <td className="py-2.5 font-medium">{c.name}</td>
                  <td className="py-2.5">{c.jurisdiction}</td>
                  <td className="py-2.5">{formatDate(c.created_at)}</td>
                  <td className="py-2.5">
                    <Badge tone={ACCEPTANCE[c.acceptance].tone} dot>
                      {ACCEPTANCE[c.acceptance].label}
                    </Badge>
                  </td>
                  <td className="py-2.5">
                    <Badge tone={ENGAGEMENT[c.engagement].tone}>{ENGAGEMENT[c.engagement].label}</Badge>
                  </td>
                  <td className="py-2.5 text-right">
                    <Link
                      href={`/admin/clients/${c.tenant_id}/engagement`}
                      className="font-medium text-brand hover:underline"
                    >
                      Engagement
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Panel>
      ) : null}
    </div>
  );
}
