import { type ReactNode, Suspense } from "react";
import { AppShell } from "@/components/app-shell";

/**
 * Review routes include dynamic segments (/review/[tenantId]/...). With cacheComponents the
 * shell reads the current path at request time, so it streams inside Suspense.
 */
export default function Layout({ children }: { children: ReactNode }) {
  return (
    <Suspense fallback={<div className="flex-1 animate-pulse bg-paper" aria-busy="true" />}>
      <AppShell>{children}</AppShell>
    </Suspense>
  );
}
