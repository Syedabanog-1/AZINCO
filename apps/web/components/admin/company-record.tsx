"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useState } from "react";
import { Alert, Field } from "@/components/auth-ui";
import { Loading } from "@/components/review/parts";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { messageFor } from "@/lib/auth/client";
import { founderApi, type RecordStatus } from "@/lib/founder/api";
import { formatDateTime } from "@/lib/review/format";

const VISIBLE_MS = 30_000;

/**
 * The company registration number, for the designated Founder only (ADR-0029). The API answers 404
 * to everyone else. Saving and showing each need a fresh authenticator code; the number is hidden
 * again after 30 seconds and when the page is left or put in the background.
 */
export function CompanyRecord() {
  const router = useRouter();
  const [status, setStatus] = useState<RecordStatus | null>(null);
  const [denied, setDenied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [number, setNumber] = useState("");
  const [saveCode, setSaveCode] = useState("");
  const [showCode, setShowCode] = useState("");
  const [shown, setShown] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void founderApi.status().then((res) => {
      if (cancelled) return;
      if (res.ok) setStatus(res.data);
      else if (res.problem.status === 401) router.replace("/login");
      else if (res.problem.status === 404) setDenied(true);
      else setError(messageFor(res.problem));
    });
    return () => {
      cancelled = true;
    };
  }, [version, router]);

  useEffect(() => {
    if (shown === null) return;
    const hide = () => setShown(null);
    const timer = setTimeout(hide, VISIBLE_MS);
    document.addEventListener("visibilitychange", hide);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", hide);
    };
  }, [shown]);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    setShown(null);
    const res = await founderApi.save(number, saveCode);
    setBusy(false);
    setSaveCode("");
    if (res.ok) {
      setNumber("");
      setNotice("The registration number is encrypted and saved.");
      setVersion((v) => v + 1);
    } else setError(messageFor(res.problem));
  }

  async function show(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    const res = await founderApi.show(showCode);
    setBusy(false);
    setShowCode("");
    if (res.ok) setShown(res.data.registration_number);
    else setError(messageFor(res.problem));
  }

  if (denied) return <PageHeader title="Page not found" description="There is nothing here for this account." />;

  return (
    <div className="space-y-8">
      <PageHeader
        title="Company registration"
        description="Encrypted and visible to the Founder only. Every save and every view is recorded in the audit trail."
      />
      {notice ? <Alert kind="success">{notice}</Alert> : null}
      {error ? <Alert kind="error">{error}</Alert> : null}
      {status === null ? (
        error ? null : (
          <Loading />
        )
      ) : (
        <>
          <Panel
            title="Registration number"
            description={status.updated_at ? `Saved ${formatDateTime(status.updated_at)}` : "Nothing is recorded yet."}
            actions={<Badge tone={status.recorded ? "ok" : "warn"}>{status.recorded ? "Recorded" : "Not recorded"}</Badge>}
          >
            {shown !== null ? (
              <div className="space-y-3">
                <p className="font-mono text-2xl tracking-wider" aria-live="polite">
                  {shown}
                </p>
                <p className="text-sm text-ink-soft">Hidden again after 30 seconds.</p>
                <Button type="button" variant="secondary" onClick={() => setShown(null)}>
                  Hide now
                </Button>
              </div>
            ) : status.recorded ? (
              <form onSubmit={(e) => void show(e)} className="max-w-sm space-y-4">
                <Field
                  label="Authenticator code"
                  value={showCode}
                  onChange={(e) => setShowCode(e.target.value)}
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={7}
                  required
                />
                <Button type="submit" disabled={busy}>
                  Show number
                </Button>
              </form>
            ) : (
              <p className="text-sm text-ink-soft">Use the form below to record it.</p>
            )}
          </Panel>

          <Panel title={status.recorded ? "Replace the number" : "Record the number"}>
            <form onSubmit={(e) => void save(e)} className="max-w-sm space-y-4">
              <Field
                label="Registration number"
                hint="13 digits for an individual, 7 to 8 for a company or AOP."
                type="password"
                value={number}
                onChange={(e) => setNumber(e.target.value)}
                inputMode="numeric"
                autoComplete="off"
                maxLength={32}
                required
              />
              <Field
                label="Authenticator code"
                value={saveCode}
                onChange={(e) => setSaveCode(e.target.value)}
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={7}
                required
              />
              <Button type="submit" disabled={busy}>
                Encrypt and save
              </Button>
            </form>
          </Panel>
        </>
      )}
    </div>
  );
}
