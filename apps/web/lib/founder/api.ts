"use client";

// Founder-only company registration number (ADR-0029). Never cache, store or log the number.
import { apiCall } from "@/lib/auth/client";

const PATH = "platform/founder/company-registration";

export type RecordStatus = { recorded: boolean; updated_at: string | null };

export const founderApi = {
  status: () => apiCall<RecordStatus>(PATH),
  save: (registration_number: string, code: string) =>
    apiCall<undefined>(PATH, { method: "PUT", body: { registration_number, code } }),
  show: (code: string) =>
    apiCall<{ registration_number: string }>(`${PATH}/show`, { method: "POST", body: { code } }),
};
