import type { Metadata } from "next";
import { PlatformClients } from "@/components/admin/clients";

export const metadata: Metadata = { title: "Clients and engagements" };

export default function Page() {
  return <PlatformClients />;
}
