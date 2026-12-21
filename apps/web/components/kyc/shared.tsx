"use client";

import { type ReactNode, type SelectHTMLAttributes, useId } from "react";
import { Alert } from "@/components/auth-ui";
import { Badge } from "@/components/ui";
import type { Problem } from "@/lib/auth/client";
import { messageFor } from "@/lib/auth/client";
import {
  type Band,
  ITEM_STATUS_LABEL,
  type ItemStatus,
  type PolicyBasis,
  problemLines,
} from "@/lib/kyc/api";

export function SelectField({
  label,
  hint,
  children,
  ...props
}: { label: string; hint?: string; children: ReactNode } & SelectHTMLAttributes<HTMLSelectElement>) {
  const hintId = useId();
  return (
    <label className="block">
      <span className="text-sm font-medium">{label}</span>
      <select
        {...props}
        aria-describedby={hint ? hintId : undefined}
        className="mt-1.5 block w-full rounded-md border border-line bg-surface px-3 py-2.5 text-[15px] outline-none hover:border-ink-faint focus:border-brand focus:ring-2 focus:ring-brand/15"
      >
        {children}
      </select>
      {hint ? (
        <span id={hintId} className="mt-1.5 block text-xs text-ink-soft">
          {hint}
        </span>
      ) : null}
    </label>
  );
}

const ITEM_TONE: Record<ItemStatus, "ok" | "fail" | "warn" | "neutral" | "brand"> = {
  missing: "warn",
  submitted: "brand",
  verified: "ok",
  rejected: "fail",
  alternative_accepted: "ok",
  not_required: "neutral",
};

export function ItemStatusBadge({ status }: { status: ItemStatus }) {
  return (
    <Badge tone={ITEM_TONE[status]} dot>
      {ITEM_STATUS_LABEL[status]}
    </Badge>
  );
}

export function BandBadge({ band }: { band: Band }) {
  const tone = { low: "ok", medium: "warn", high: "fail" } as const;
  return <Badge tone={tone[band]}>{band.charAt(0).toUpperCase() + band.slice(1)} risk</Badge>;
}

/** The API's problem, with its list of reasons when it sends one. */
export function ProblemAlert({ problem }: { problem: Problem | null }) {
  if (!problem) return null;
  const lines = problemLines(problem);
  return (
    <Alert kind="error">
      <p>{problem.status === 422 && lines.length > 0 ? (problem.detail ?? "Please check the form.") : messageFor(problem)}</p>
      {lines.length > 0 ? (
        <ul className="mt-2 list-disc pl-5">
          {lines.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      ) : null}
    </Alert>
  );
}

/** Shown wherever settings rest on draft policies: development and testing only. */
export function DraftPolicyNotice({ basis, what }: { basis: PolicyBasis | null; what: string }) {
  if (!basis || basis.production_ready) return null;
  const waiting = basis.policies.filter((p) => !(p.active && p.matches)).map((p) => p.policy);
  return (
    <Alert kind="info">
      The {what} ({basis.pack.id} {basis.pack.version}) are a draft awaiting approval
      {waiting.length ? ` (${waiting.join(", ")})` : ""}. Use them for testing only, not for real clients.
    </Alert>
  );
}

export function SectionNav({ items }: { items: { id: string; label: string }[] }) {
  return (
    <nav aria-label="On this page" className="flex flex-wrap gap-2">
      {items.map((i) => (
        <a
          key={i.id}
          href={`#${i.id}`}
          className="rounded-full bg-surface px-3.5 py-1.5 text-sm font-medium text-ink-soft ring-1 ring-line hover:text-ink"
        >
          {i.label}
        </a>
      ))}
    </nav>
  );
}
