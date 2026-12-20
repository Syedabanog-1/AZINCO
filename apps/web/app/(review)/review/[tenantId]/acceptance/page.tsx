import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { AcceptanceWorkspace } from "@/components/review/kyc/acceptance-page";
import { isUuid } from "@/lib/review/ids";

export const metadata: Metadata = { title: "Client acceptance" };

export default async function Page({ params }: { params: Promise<{ tenantId: string }> }) {
  const { tenantId } = await params;
  if (!isUuid(tenantId)) notFound();
  return <AcceptanceWorkspace tenantId={tenantId} />;
}
