import type { Metadata } from "next";
import { ReviewerLicencesAdmin } from "@/components/admin/reviewer-licences";

export const metadata: Metadata = { title: "Reviewer licences" };

export default function Page() {
  return <ReviewerLicencesAdmin />;
}
