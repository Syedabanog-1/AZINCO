import type { Metadata } from "next";
import { ClientEngagementPage } from "@/components/client/engagement";

export const metadata: Metadata = { title: "Engagement letter" };

export default function Page() {
  return <ClientEngagementPage />;
}
