"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { SectionNav } from "@/components/kyc/shared";
import { BackLink, Loading } from "@/components/review/parts";
import { PageHeader } from "@/components/ui";
import { apiCall, type Me, messageFor } from "@/lib/auth/client";
import {
  type AcceptanceDetail,
  type ChecklistResponse,
  kycApi,
  type Party,
  type RiskState,
  type SanctionsState,
} from "@/lib/kyc/api";
import { ReviewChecklist } from "./checklist";
import { ReviewDecision } from "./decision";
import { ReviewPep } from "./pep";
import { ReviewRisk } from "./risk";
import { ReviewSanctions } from "./sanctions";

/**
 * Reviewer workspace for client acceptance (BS §9.6): documents, PEP, sanctions, risk and the
 * decision on one page, in the order the work is done. Every rule is enforced by the API and the
 * database; this page shows the state and records decisions.
 */
export function AcceptanceWorkspace({ tenantId }: { tenantId: string }) {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [detail, setDetail] = useState<AcceptanceDetail | null>(null);
  const [parties, setParties] = useState<Party[]>([]);
  const [checklist, setChecklist] = useState<ChecklistResponse | null>(null);
  const [sanctions, setSanctions] = useState<SanctionsState | null>(null);
  const [risk, setRisk] = useState<RiskState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((r) => {
      if (cancelled) return;
      if (r.ok) setMe(r.data);
      else if (r.problem.status === 401) router.replace("/login");
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    let cancelled = false;
    void Promise.all([
      kycApi.acceptance(tenantId),
      kycApi.parties(tenantId),
      kycApi.checklist(tenantId),
      kycApi.sanctions(tenantId),
      kycApi.risk(tenantId),
    ]).then(([a, p, c, s, r]) => {
      if (cancelled) return;
      if (a.ok) setDetail(a.data);
      else if (a.problem.status === 401) router.replace("/login");
      else setError(messageFor(a.problem));
      if (p.ok) setParties(p.data.parties);
      if (c.ok) setChecklist(c.data);
      setSanctions(s.ok ? s.data : null);
      setRisk(r.ok ? r.data : null);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, router, version]);

  const membership = me?.memberships.find((m) => m.tenant_id === tenantId);
  const perms = new Set(membership?.permissions ?? []);
  const isReviewer = perms.has("kyc:verify");
  const isSecond = perms.has("review:second_approve");

  if (error) {
    return (
      <div className="space-y-4">
        <BackLink href={`/review/${tenantId}`}>Review queue</BackLink>
        <Alert kind="error">{error}</Alert>
      </div>
    );
  }
  if (!detail || !me) return <Loading />;

  return (
    <div className="space-y-8">
      <div className="space-y-4">
        <BackLink href={`/review/${tenantId}`}>Review queue</BackLink>
        <PageHeader
          title={`Client acceptance${membership ? `: ${membership.tenant_name}` : ""}`}
          description="Work top to bottom: documents, politically exposed persons, sanctions, risk, then the decision."
        />
      </div>
      {!me.mfa_satisfied ? (
        <Alert kind="error">Decisions here need a verified MFA session. Sign in again with your authenticator code.</Alert>
      ) : null}
      <SectionNav
        items={[
          { id: "documents", label: "Documents" },
          { id: "pep", label: "PEP" },
          { id: "sanctions", label: "Sanctions" },
          { id: "risk", label: "Risk" },
          { id: "decision", label: "Decision" },
        ]}
      />
      <ReviewChecklist tenantId={tenantId} data={checklist} parties={parties} canDecide={isReviewer} onChange={reload} />
      <ReviewPep tenantId={tenantId} persons={detail.persons} canDecide={isReviewer} onChange={reload} />
      <ReviewSanctions tenantId={tenantId} state={sanctions} canDecide={isReviewer} onChange={reload} />
      <ReviewRisk
        tenantId={tenantId}
        state={risk}
        canPrepare={isReviewer}
        canConfirm={isReviewer || isSecond}
        isSecondReviewer={membership?.role === "second_reviewer"}
        onChange={reload}
      />
      <ReviewDecision tenantId={tenantId} detail={detail} onChange={reload} />
    </div>
  );
}
