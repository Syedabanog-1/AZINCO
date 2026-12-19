import type { Metadata } from "next";
import { ReviewHome } from "@/components/review/review-home";

export const metadata: Metadata = { title: "Review queue" };

export default function Page() {
  return <ReviewHome />;
}
