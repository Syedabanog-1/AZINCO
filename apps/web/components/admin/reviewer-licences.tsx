"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { messageFor } from "@/lib/auth/client";
import { type OfficerLicence, officerApi } from "@/lib/review/api";
import { formatDate, formatDateTime } from "@/lib/review/format";
import { Empty, Loading, TextArea } from "@/components/review/parts";

type Status = "pending" | "verified" | "revoked";
const TABS: { status: Status; label: string }[] = [
  { status: "pending", label: "Awaiting verification" },
  { status: "verified", label: "Verified" },
  { status: "revoked", label: "Revoked" },
];

/**
 * Compliance officers record that a reviewer's licence was checked with the professional body
 * (BS §8.7). AZINCO does not contact the body itself: the note says how it was checked. Nobody
 * decides on their own licence; the API and the database refuse it.
 */
export function ReviewerLicencesAdmin() {
  const router = useRouter();
  const [tab, setTab] = useState<Status>("pending");
  const [items, setItems] = useState<OfficerLicence[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void officerApi.list(tab).then((res) => {
      if (cancelled) return;
      if (res.ok) setItems(res.data.licences);
      else if (res.problem.status === 401) router.replace("/login");
      else setError(messageFor(res.problem));
    });
    return () => {
      cancelled = true;
    };
  }, [tab, version, router]);

  async function decide(l: OfficerLicence, decision: "verify" | "revoke") {
    const note = (notes[l.id] ?? "").trim();
    if (note.length < 3) {
      setError("Write how the licence was checked (at least 3 characters).");
      return;
    }
    setError(null);
    const res = await officerApi.decide(l.id, decision, note);
    if (res.ok) {
      setNotice(`${l.holder_name}: licence ${decision === "verify" ? "verified" : "revoked"}.`);
      setNotes((n) => ({ ...n, [l.id]: "" }));
      setVersion((v) => v + 1);
    } else setError(messageFor(res.problem));
  }

  return (
    <div className="space-y-8">
      <PageHeader
        title="Reviewer licences"
        description="Check each licence with the professional body, then record the decision and how you checked it. Approvals require a verified licence for the client's jurisdiction."
      />
      {notice ? <Alert kind="success">{notice}</Alert> : null}
      {error ? <Alert kind="error">{error}</Alert> : null}

      <div role="tablist" aria-label="Licence status" className="flex gap-2">
        {TABS.map((t) => (
          <button
            key={t.status}
            role="tab"
            aria-selected={tab === t.status}
            onClick={() => {
              if (t.status === tab) return;
              setItems(null);
              setTab(t.status);
            }}
            className={`rounded-full px-3.5 py-1.5 text-sm font-medium ${
              tab === t.status ? "bg-brand text-white" : "bg-surface text-ink-soft ring-1 ring-line hover:text-ink"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {items === null ? (
        <Loading />
      ) : items.length === 0 ? (
        <Empty title="Nothing here">No licences in this status.</Empty>
      ) : (
        <div className="space-y-4">
          {items.map((l) => (
            <Panel
              key={l.id}
              title={`${l.holder_name} · ${l.jurisdiction}`}
              description={`${l.professional_body} · ${l.licence_number}`}
              actions={<Badge tone={l.status === "verified" ? "ok" : l.status === "revoked" ? "fail" : "warn"}>{l.status}</Badge>}
            >
              <dl className="grid gap-3 text-sm sm:grid-cols-3">
                <div>
                  <dt className="text-ink-soft">Valid</dt>
                  <dd className="font-medium">
                    {formatDate(l.valid_from)} &ndash; {l.valid_until ? formatDate(l.valid_until) : "no expiry"}
                  </dd>
                </div>
                <div>
                  <dt className="text-ink-soft">Recorded</dt>
                  <dd className="font-medium">{formatDateTime(l.created_at)}</dd>
                </div>
                {l.verified_at ? (
                  <div>
                    <dt className="text-ink-soft">Decided</dt>
                    <dd className="font-medium">{formatDateTime(l.verified_at)}</dd>
                  </div>
                ) : null}
              </dl>
              {l.decision_note ? <p className="mt-3 text-sm text-ink-soft">Note: {l.decision_note}</p> : null}
              {l.status !== "revoked" ? (
                <div className="mt-4 space-y-3">
                  <TextArea
                    label={l.status === "pending" ? "How was it checked?" : "Reason for revoking"}
                    value={notes[l.id] ?? ""}
                    onChange={(e) => setNotes((n) => ({ ...n, [l.id]: e.target.value }))}
                    maxLength={500}
                    className="min-h-16"
                  />
                  <div className="flex gap-3">
                    {l.status === "pending" ? (
                      <Button type="button" onClick={() => void decide(l, "verify")}>
                        Verify
                      </Button>
                    ) : null}
                    <Button type="button" variant="secondary" onClick={() => void decide(l, "revoke")}>
                      Revoke
                    </Button>
                  </div>
                </div>
              ) : null}
            </Panel>
          ))}
        </div>
      )}
    </div>
  );
}
