import type { Metadata } from "next";
import { MyLicences } from "@/components/review/licences";

export const metadata: Metadata = { title: "My licences" };

export default function Page() {
  return <MyLicences />;
}
