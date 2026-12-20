import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { ClientTask } from "@/components/tasks/client-task";
import { isUuid } from "@/lib/review/ids";

export const metadata: Metadata = { title: "Task" };

export default async function Page({ params }: { params: Promise<{ taskId: string }> }) {
  const { taskId } = await params;
  if (!isUuid(taskId)) notFound();
  return <ClientTask taskId={taskId} />;
}
