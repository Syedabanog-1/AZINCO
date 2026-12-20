"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { LetterView } from "@/components/engagement/letter";
import { ProblemAlert } from "@/components/kyc/shared";
import { Empty, Loading } from "@/components/review/parts";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { apiCall, type Me, type Problem } from "@/lib/auth/client";
import { type ClientEngagement, engagementApi, shortHash } from "@/lib/engagement/api";
import { formatDate, formatDateTime } from "@/lib/review/format";

/**
 * The client's engagement letter (Base Standard §9.1; ADR-0025). AZINCO issues it after the
 * client is accepted; an owner reads it and accepts it with name, title and two consents. Work
 * starts only once it is in force.
 */
export function ClientEngagementPage() {
  const router = useRouter();
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [canSign, setCanSign] = useState(false);
  const [data, setData] = useState<ClientEngagement | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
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
      const owner = res.data.memberships.find((m) => m.permissions.includes("engagement:sign"));
      const any = owner ?? res.data.memberships.find((m) => m.permissions.includes("tenant:read"));
      setTenantId(any ? any.tenant_id : "");
      setCanSign(Boolean(owner));
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    if (!tenantId) return;
    let cancelled = false;
    void engagementApi.current(tenantId).then((res) => {
      if (cancelled) return;
      if (res.ok) setData(res.data);
      else setProblem(res.problem);
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, version]);

  if (tenantId === "") {
    return <Empty title="No client workspace">Start onboarding first; the engagement letter follows it.</Empty>;
  }
  if (!tenantId || (data === null && problem === null)) return <Loading />;

  const inForce = data?.in_force ?? null;
  const offer = data?.offer ?? null;

  return (
    <div className="space-y-8">
      <PageHeader
        title="Engagement letter"
        description="The terms on which AZINCO works for you: services, period, delivery mode, fees and how the work is prepared. Work starts only after you accept it."
        status={
          inForce ? (
            <Badge tone="ok" dot>
              In force
            </Badge>
          ) : offer ? (
            <Badge tone="brand" dot>
              Waiting for your acceptance
            </Badge>
          ) : (
            <Badge tone="warn" dot>
              Not issued yet
            </Badge>
          )
        }
      />
      {notice ? <Alert kind="success">{notice}</Alert> : null}
      <ProblemAlert problem={problem} />

      {data && !inForce && !offer ? (
        <Empty title="No engagement letter yet">
          {data.acceptance === "accepted"
            ? "Your identity checks are complete. AZINCO will issue your engagement letter here."
            : "AZINCO issues the engagement letter after the identity and acceptance checks are complete."}
        </Empty>
      ) : null}

      {offer ? (
        <OfferPanel
          tenantId={tenantId}
          offer={offer}
          canSign={canSign}
          onAccepted={() => {
            setNotice("Thank you. The engagement letter is accepted and now in force.");
            reload();
          }}
        />
      ) : null}

      {inForce ? (
        <Panel
          title="Engagement in force"
          description={`${inForce.delivery_mode_title} · ${inForce.payment_model_title} · ${formatDate(inForce.period_start)} to ${formatDate(inForce.period_end)}`}
        >
          {inForce.signature ? (
            <dl className="mb-4 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-3">
              <div>
                <dt className="text-ink-soft">Accepted by</dt>
                <dd className="font-medium">
                  {inForce.signature.signer_name}, {inForce.signature.signer_title}
                </dd>
              </div>
              <div>
                <dt className="text-ink-soft">Accepted on</dt>
                <dd className="font-medium">{formatDateTime(inForce.signature.signed_at)}</dd>
              </div>
              <div>
                <dt className="text-ink-soft">Signature record</dt>
                <dd className="font-mono" title={inForce.signature.signature_sha256}>
                  {shortHash(inForce.signature.signature_sha256)}…
                </dd>
              </div>
            </dl>
          ) : null}
          <LetterView text={inForce.letter_text} sha256={inForce.letter_sha256} />
        </Panel>
      ) : null}
    </div>
  );
}

function OfferPanel({
  tenantId,
  offer,
  canSign,
  onAccepted,
}: {
  tenantId: string;
  offer: NonNullable<ClientEngagement["offer"]>;
  canSign: boolean;
  onAccepted: () => void;
}) {
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [agree, setAgree] = useState(false);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setProblem(null);
    const res = await engagementApi.accept(tenantId, offer.id, {
      signer_name: name.trim(),
      signer_title: title.trim(),
      letter_sha256: offer.letter_sha256,
      agree_terms: agree,
      consent_ai: consent,
    });
    setBusy(false);
    if (res.ok) onAccepted();
    else setProblem(res.problem);
  }

  const ready = name.trim().length >= 2 && title.trim().length >= 2 && agree && consent;
  return (
    <Panel
      title={offer.expired ? "This letter has expired" : "Your engagement letter"}
      description={`Issued ${formatDateTime(offer.issued_at)} · open until ${formatDateTime(offer.offer_expires_at)}`}
    >
      <LetterView text={offer.letter_text} sha256={offer.letter_sha256} />
      {offer.expired ? (
        <div className="mt-4">
          <Alert kind="info">This letter can no longer be accepted. Ask AZINCO to issue a new one.</Alert>
        </div>
      ) : canSign ? (
        <form onSubmit={submit} className="mt-6 space-y-4 border-t border-line-soft pt-5">
          <h3 className="font-sans text-base font-semibold tracking-normal">Accept on behalf of the client</h3>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label="Your full name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              minLength={2}
              maxLength={100}
              required
              autoComplete="name"
            />
            <Field
              label="Your title"
              hint="For example Director or Proprietor."
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              minLength={2}
              maxLength={100}
              required
              autoComplete="organization-title"
            />
          </div>
          <label className="flex items-start gap-3 text-sm">
            <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} className="mt-1" />
            <span>
              I have read this letter and I am authorised to accept its terms on behalf of the client.
            </span>
          </label>
          <label className="flex items-start gap-3 text-sm">
            <input
              type="checkbox"
              checked={consent}
              onChange={(e) => setConsent(e.target.checked)}
              className="mt-1"
            />
            <span>
              I consent to the processing of our documents by the AI providers AZINCO has approved, under the
              review of a qualified Reviewer of Record, as described in the letter.
            </span>
          </label>
          <ProblemAlert problem={problem} />
          <div className="flex flex-wrap items-center gap-3">
            <Button type="submit" disabled={!ready || busy}>
              {busy ? "Accepting…" : "Accept engagement letter"}
            </Button>
            <span className="text-xs text-ink-soft">
              We record your name, title, the time, and a fingerprint of this letter and of your connection.
            </span>
          </div>
        </form>
      ) : (
        <div className="mt-4">
          <Alert kind="info">An owner of the business accepts the engagement letter.</Alert>
        </div>
      )}
    </Panel>
  );
}
