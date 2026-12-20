import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { TasksPage } from "@/components/tasks/list";
import { isUuid } from "@/lib/review/ids";

export const metadata: Metadata = { title: "Tasks" };

export default async function Page({ params }: { params: Promise<{ tenantId: string }> }) {
  const { tenantId } = await params;
  if (!isUuid(tenantId)) notFound();
  return <TasksPage viewer="staff" tenantId={tenantId} />;
}
