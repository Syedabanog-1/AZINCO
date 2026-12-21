"use client";

import Link from "next/link";
import { type ReactNode, type TextareaHTMLAttributes, useId } from "react";
import { Badge } from "@/components/ui";
import { formatAmount, isZero } from "@/lib/review/format";
import { type JournalStatus, STATUS_LABEL } from "@/lib/review/api";

/** An exact amount, right-aligned in tabular figures; blank for zero. */
export function Amount({ value, strong = false }: { value: string; strong?: boolean }) {
  if (isZero(value)) return <span aria-hidden />;
  return <span className={strong ? "font-semibold" : undefined}>{formatAmount(value)}</span>;
}

export function StatusBadge({ status }: { status: JournalStatus }) {
  const tone = { draft: "warn", posted: "ok", reversed: "neutral", discarded: "neutral" } as const;
  return (
    <Badge tone={tone[status]} dot>
      {STATUS_LABEL[status]}
    </Badge>
  );
}

export function TextArea({
  label,
  hint,
  ...props
}: { label: string; hint?: string } & TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const hintId = useId();
  return (
    <label className="block">
      <span className="text-sm font-medium">{label}</span>
      <textarea
        {...props}
        aria-describedby={hint ? hintId : undefined}
        className="mt-1.5 block min-h-24 w-full rounded-md border border-line bg-surface px-3 py-2.5 text-[15px] outline-none placeholder:text-ink-faint hover:border-ink-faint focus:border-brand focus:ring-2 focus:ring-brand/15"
      />
      {hint ? (
        <span id={hintId} className="mt-1.5 block text-xs text-ink-soft">
          {hint}
        </span>
      ) : null}
    </label>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return <div className="h-40 animate-pulse rounded-lg bg-line/50" aria-busy="true" aria-label={label} />;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-line bg-surface px-6 py-10 text-center">
      <p className="font-semibold">{title}</p>
      {children ? <div className="mt-1 text-sm text-ink-soft">{children}</div> : null}
    </div>
  );
}

export function BackLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="text-sm font-medium text-brand hover:underline">
      &larr; {children}
    </Link>
  );
}
