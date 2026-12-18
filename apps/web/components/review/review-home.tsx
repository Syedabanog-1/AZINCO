"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { Badge, ButtonLink, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, messageFor } from "@/lib/auth/client";
import { type Licence, REVIEW_ROLES, reviewApi } from "@/lib/review/api";
import { Empty, Loading } from "./parts";

/** Reviewer landing page: the workspaces this reviewer serves and whether they can approve. */
export function ReviewHome() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [licences, setLicences] = useState<Licence[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const res = await apiCall<Me>("me");
      if (cancelled) return;
      if (!res.ok) {
        if (res.problem.status === 401) router.replace("/login");
        else setError(messageFor(res.problem));
        return;
      }
      setMe(res.data);
      const lic = await reviewApi.myLicences();
      if (!cancelled && lic.ok) setLicences(lic.data.licences);
    })();
    return () => {
      cancelled = true;
    };
  }, [router]);

  if (error) return <Alert kind="error">{error}</Alert>;
  if (!me) return <Loading />;

  const workspaces = me.memberships.filter((m) => REVIEW_ROLES.has(m.role));
  const usable = (licences ?? []).filter((l) => l.usable_for_approval);
  const pending = (licences ?? []).filter((l) => l.status === "pending");

  return (
    <div className="space-y-8">
      <PageHeader
        title="Review queue"
        description="Every item is checked and approved by a Reviewer of Record before anything is posted to a client's books."
        actions={
          <ButtonLink href="/review/licences" variant="secondary">
            My licences
          </ButtonLink>
        }
      />

      {!me.mfa_satisfied ? (
        <Alert kind="error">
          Your role requires multi-factor authentication. <Link href="/account" className="underline">Set it up</Link>{" "}
          before reviewing.
        </Alert>
      ) : null}
      {licences && usable.length === 0 ? (
        <Alert kind="info">
          You can review, ask questions and edit drafts, but approving needs a verified licence for the client&rsquo;s
          jurisdiction.{" "}
          {pending.length > 0 ? `${pending.length} licence(s) await verification.` : null}{" "}
          <Link href="/review/licences" className="font-medium text-brand underline">
            Manage licences
          </Link>
        </Alert>
      ) : null}

      <Panel title="Client workspaces" description="Choose a workspace to open its review queue.">
        {workspaces.length === 0 ? (
          <Empty title="No workspaces assigned">You are not a reviewer for any client workspace yet.</Empty>
        ) : (
          <ul className="divide-y divide-line-soft">
            {workspaces.map((w) => (
              <li key={w.tenant_id}>
                <Link
                  href={`/review/${w.tenant_id}`}
                  className="flex items-center justify-between gap-4 py-3 hover:text-brand"
                >
                  <span className="font-medium">{w.tenant_name}</span>
                  <Badge tone={w.role === "reviewer" ? "brand" : "seal"}>
                    {w.role === "reviewer" ? "Reviewer" : "Second reviewer"}
                  </Badge>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Panel>

      {usable.length > 0 ? (
        <p className="text-sm text-ink-soft">
          Approving as a licensed reviewer for: {usable.map((l) => l.jurisdiction).join(", ")}.
        </p>
      ) : null}
    </div>
  );
}
