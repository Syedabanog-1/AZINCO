import type { Metadata } from "next";
import { ClientDocuments } from "@/components/client/documents";

export const metadata: Metadata = { title: "Documents" };

export default function Page() {
  return <ClientDocuments />;
}
