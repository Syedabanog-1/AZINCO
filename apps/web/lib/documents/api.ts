import { apiCall, type Problem, type Result } from "@/lib/auth/client";

export type DocumentStatus = "pending_upload" | "scan_failed" | "clean" | "quarantined" | "rejected";
export type Purpose = "general" | "kyc" | "opening_balances" | "bookkeeping";

export type StoredDocument = {
  id: string;
  file_name: string;
  content_type: string;
  size_bytes: number;
  purpose: Purpose;
  status: DocumentStatus;
  sha256: string | null;
  reject_reason: string | null;
  reject_message: string | null;
  scan_signature: string | null;
  scan_engine: string | null;
  scanned_at: string | null;
  duplicate_of: string | null;
  uploaded_by: string;
  created_at: string;
  completed_at: string | null;
};

export type UploadForm = { url: string; fields: Record<string, string>; expires_at: string };

export type StartedUpload = {
  document: StoredDocument;
  upload: UploadForm;
  possible_duplicate_of: { id: string; file_name: string; uploaded_at: string } | null;
};

const base = (tenantId: string) => `tenants/${tenantId}/documents`;

export const documentsApi = {
  list: (tenantId: string) =>
    apiCall<{ count: number; documents: StoredDocument[] }>(base(tenantId)),
  start: (
    tenantId: string,
    body: { file_name: string; content_type: string; size_bytes: number; sha256: string; purpose: Purpose },
  ) => apiCall<StartedUpload>(base(tenantId), { method: "POST", body }),
  complete: (tenantId: string, documentId: string) =>
    apiCall<StoredDocument>(`${base(tenantId)}/${documentId}/complete`, { method: "POST" }),
  downloadLink: (tenantId: string, documentId: string) =>
    apiCall<{ url: string; expires_at: string }>(`${base(tenantId)}/${documentId}/download-link`, {
      method: "POST",
    }),
};

/** The API's own words for upload problems are written for the client; show them. */
export function uploadMessage(problem: Problem): string {
  if (problem.detail) return problem.detail;
  return problem.status === 0 ? "Network error. Check your connection." : problem.title;
}

/**
 * Post the file straight to object storage with the signed form (the API never carries the bytes).
 * XMLHttpRequest rather than fetch, because only it reports upload progress.
 */
export function sendToStorage(form: UploadForm, file: Blob, onProgress: (fraction: number) => void): Promise<Result<null>> {
  return new Promise((resolve) => {
    const body = new FormData();
    for (const [name, value] of Object.entries(form.fields)) body.append(name, value);
    body.append("file", file); // must be the last field of an S3 POST form
    const xhr = new XMLHttpRequest();
    xhr.open("POST", form.url);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve({ ok: true, data: null });
      else
        resolve({
          ok: false,
          problem: { status: xhr.status, title: "Upload refused", detail: "Storage refused the file. Try again." },
        });
    };
    xhr.onerror = () =>
      resolve({
        ok: false,
        problem: { status: 0, title: "Network error", detail: "The upload did not reach storage. Try again." },
      });
    xhr.send(body);
  });
}

export const STATUS_TEXT: Record<DocumentStatus, string> = {
  pending_upload: "Uploading",
  scan_failed: "Scan pending",
  clean: "Ready",
  quarantined: "Blocked: virus found",
  rejected: "Rejected",
};

export const PURPOSE_TEXT: Record<Purpose, string> = {
  bookkeeping: "Bookkeeping records",
  kyc: "Identity and business (KYC)",
  opening_balances: "Opening balances",
  general: "Other",
};
