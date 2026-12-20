import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { EngagementAdmin } from "@/components/admin/engagement";
import { isUuid } from "@/lib/review/ids";

export const metadata: Metadata = { title: "Engagement" };

export default async function Page({ params }: { params: Promise<{ tenantId: string }> }) {
  const { tenantId } = await params;
  if (!isUuid(tenantId)) notFound();
  return <EngagementAdmin tenantId={tenantId} />;
}
