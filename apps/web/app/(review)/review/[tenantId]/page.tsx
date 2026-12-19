import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { ReviewQueue } from "@/components/review/queue";
import { isUuid } from "@/lib/review/ids";

export const metadata: Metadata = { title: "Review queue" };

export default async function Page({ params }: { params: Promise<{ tenantId: string }> }) {
  const { tenantId } = await params;
  if (!isUuid(tenantId)) notFound();
  return <ReviewQueue tenantId={tenantId} />;
}
