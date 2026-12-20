import type { Metadata } from "next";
import { PaymentsAdmin } from "@/components/payments/admin";

export const metadata: Metadata = { title: "Payments" };

export default function Page() {
  return <PaymentsAdmin />;
}
