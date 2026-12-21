import type { Metadata } from "next";
import { ClientKyc } from "@/components/client/kyc";

export const metadata: Metadata = { title: "Identity and acceptance" };

export default function Page() {
  return <ClientKyc />;
}
