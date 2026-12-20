"use client";

// One file through the secure upload flow (ADR-0019): checks in the browser, a signed storage
// form from the API, the bytes straight to storage, then the API's virus scan. The document can
// be used only once the scan says "clean".
import type { Result } from "@/lib/auth/client";
import { documentsApi, type Purpose, sendToStorage, type StoredDocument, uploadMessage } from "@/lib/documents/api";
import { preCheck, sha256Hex } from "@/lib/documents/rules";

export async function uploadDocument(
  tenantId: string,
  file: File,
  purpose: Purpose,
  onProgress: (fraction: number) => void = () => {},
): Promise<Result<StoredDocument>> {
  const fail = (detail: string): Result<StoredDocument> => ({
    ok: false,
    problem: { status: 0, title: "Not uploaded", detail },
  });
  const check = preCheck(file.name, file.size);
  if (!check.ok) return fail(check.message);
  let sha256: string;
  try {
    sha256 = await sha256Hex(await file.arrayBuffer());
  } catch {
    return fail("The file could not be read.");
  }
  const started = await documentsApi.start(tenantId, {
    file_name: file.name,
    content_type: check.contentType,
    size_bytes: file.size,
    sha256,
    purpose,
  });
  if (!started.ok) return fail(uploadMessage(started.problem));
  const sent = await sendToStorage(started.data.upload, file, onProgress);
  if (!sent.ok) return fail(uploadMessage(sent.problem));
  const done = await documentsApi.complete(tenantId, started.data.document.id);
  if (!done.ok) {
    return fail(
      done.problem.code === "scan_unavailable"
        ? "Uploaded, but the virus scan is busy. Try attaching it again in a minute."
        : uploadMessage(done.problem),
    );
  }
  if (done.data.status !== "clean") {
    return fail(done.data.reject_message ?? "The file did not pass the virus scan and cannot be used.");
  }
  return { ok: true, data: done.data };
}
