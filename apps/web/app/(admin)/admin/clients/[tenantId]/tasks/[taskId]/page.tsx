import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { TaskDetailView } from "@/components/tasks/detail";
import { isUuid } from "@/lib/review/ids";

export const metadata: Metadata = { title: "Task" };

export default async function Page({ params }: { params: Promise<{ tenantId: string; taskId: string }> }) {
  const { tenantId, taskId } = await params;
  if (!isUuid(tenantId) || !isUuid(taskId)) notFound();
  return <TaskDetailView tenantId={tenantId} taskId={taskId} viewer="admin" backHref={`/admin/clients/${tenantId}/tasks`} />;
}
