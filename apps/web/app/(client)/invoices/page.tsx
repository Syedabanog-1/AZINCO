import type { Metadata } from "next";
import { ClientInvoices } from "@/components/payments/client-invoices";

export const metadata: Metadata = { title: "Invoices" };

export default function Page() {
  return <ClientInvoices />;
}
