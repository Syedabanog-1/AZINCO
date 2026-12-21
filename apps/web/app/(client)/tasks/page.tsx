import type { Metadata } from "next";
import { TasksPage } from "@/components/tasks/list";

export const metadata: Metadata = { title: "Tasks" };

export default function Page() {
  return <TasksPage viewer="client" />;
}
