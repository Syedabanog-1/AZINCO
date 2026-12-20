"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Empty, Loading } from "@/components/review/parts";
import { TaskDetailView } from "@/components/tasks/detail";
import { apiCall, type Me } from "@/lib/auth/client";

/** The client's own task: the workspace comes from the signed-in membership. */
export function ClientTask({ taskId }: { taskId: string }) {
  const router = useRouter();
  const [tenantId, setTenantId] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((res) => {
      if (cancelled) return;
      if (!res.ok) {
        if (res.problem.status === 401) router.replace("/login");
        return;
      }
      setTenantId(res.data.memberships.find((m) => m.permissions.includes("task:read"))?.tenant_id ?? "");
    });
    return () => {
      cancelled = true;
    };
  }, [router]);
  if (tenantId === "") return <Empty title="No client workspace" />;
  if (!tenantId) return <Loading />;
  return <TaskDetailView tenantId={tenantId} taskId={taskId} viewer="client" backHref="/tasks" />;
}
