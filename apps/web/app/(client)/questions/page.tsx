import type { Metadata } from "next";
import { ClientQuestions } from "@/components/client/questions";

export const metadata: Metadata = { title: "Questions from your reviewer" };

export default function Page() {
  return <ClientQuestions />;
}
