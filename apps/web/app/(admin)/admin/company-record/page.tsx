import type { Metadata } from "next";
import { CompanyRecord } from "@/components/admin/company-record";

export const metadata: Metadata = { title: "Company registration", robots: { index: false } };

export default function Page() {
  return <CompanyRecord />;
}
