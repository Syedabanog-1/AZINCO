import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { JournalView } from "@/components/review/journal-view";
import { isUuid } from "@/lib/review/ids";

export const metadata: Metadata = { title: "Review journal" };

export default async function Page({ params }: { params: Promise<{ tenantId: string; journalId: string }> }) {
  const { tenantId, journalId } = await params;
  if (!isUuid(tenantId) || !isUuid(journalId)) notFound();
  return <JournalView tenantId={tenantId} journalId={journalId} />;
}
