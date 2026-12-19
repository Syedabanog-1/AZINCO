"use client";

import { useRouter } from "next/navigation";
import { type DragEvent, useEffect, useRef, useState } from "react";
import { Alert } from "@/components/auth-ui";
import { Badge, Button, PageHeader, Panel } from "@/components/ui";
import { Empty, Loading } from "@/components/review/parts";
import { apiCall, type Me, messageFor } from "@/lib/auth/client";
import {
  type DocumentStatus,
  documentsApi,
  PURPOSE_TEXT,
  type Purpose,
  sendToStorage,
  STATUS_TEXT,
  type StoredDocument,
  uploadMessage,
} from "@/lib/documents/api";
import { ACCEPT_ATTRIBUTE, ACCEPTED_TYPES, formatBytes, MAX_UPLOAD_BYTES, preCheck, sha256Hex } from "@/lib/documents/rules";
import { formatDateTime } from "@/lib/review/format";

type Phase = "checking" | "uploading" | "scanning" | "done" | "failed";
type Item = {
  key: string;
  name: string;
  size: number;
  phase: Phase;
  progress: number;
  message: string | null;
  duplicateOf: string | null;
  result: StoredDocument | null;
};

const TONE: Record<DocumentStatus, "ok" | "fail" | "warn" | "neutral"> = {
  clean: "ok",
  quarantined: "fail",
  rejected: "fail",
  scan_failed: "warn",
  pending_upload: "neutral",
};

const PHASE_TEXT: Record<Phase, string> = {
  checking: "Checking",
  uploading: "Uploading",
  scanning: "Virus scan",
  done: "Done",
  failed: "Not uploaded",
};

let counter = 0;

/**
 * Client document upload (BS §4.2(4), §10.1). Files go from the browser straight to encrypted,
 * tenant-scoped storage with a short-lived signed form; every file is virus-scanned before anyone
 * can open it. Downloads use links that expire after about a minute.
 */
export function ClientDocuments() {
  const router = useRouter();
  const input = useRef<HTMLInputElement>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [docs, setDocs] = useState<StoredDocument[] | null>(null);
  const [queue, setQueue] = useState<Item[]>([]);
  const [purpose, setPurpose] = useState<Purpose>("bookkeeping");
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void apiCall<Me>("me").then((res) => {
      if (cancelled) return;
      if (!res.ok) {
        if (res.problem.status === 401) router.replace("/login");
        return;
      }
      setMe(res.data);
      const first = res.data.memberships.find((m) => m.permissions.includes("document:read"));
      setTenantId(first ? first.tenant_id : "");
    });
    return () => {
      cancelled = true;
    };
  }, [router]);

  useEffect(() => {
    if (!tenantId) return;
    let cancelled = false;
    void documentsApi.list(tenantId).then((res) => {
      if (cancelled) return;
      if (res.ok) setDocs(res.data.documents);
      else setError(messageFor(res.problem));
    });
    return () => {
      cancelled = true;
    };
  }, [tenantId, version]);

  const workspaces = (me?.memberships ?? []).filter((m) => m.permissions.includes("document:read"));
  const current = workspaces.find((w) => w.tenant_id === tenantId);
  const canUpload = current?.permissions.includes("document:upload") ?? false;

  function update(key: string, patch: Partial<Item>) {
    setQueue((q) => q.map((i) => (i.key === key ? { ...i, ...patch } : i)));
  }

  async function uploadOne(file: File, item: Item, tid: string) {
    const fail = (message: string) => update(item.key, { phase: "failed", message });
    const check = preCheck(file.name, file.size);
    if (!check.ok) return fail(check.message);
    let sha256: string;
    try {
      sha256 = await sha256Hex(await file.arrayBuffer());
    } catch {
      return fail("The file could not be read.");
    }
    const started = await documentsApi.start(tid, {
      file_name: file.name,
      content_type: check.contentType,
      size_bytes: file.size,
      sha256,
      purpose,
    });
    if (!started.ok) return fail(uploadMessage(started.problem));
    const { document, upload, possible_duplicate_of } = started.data;
    update(item.key, { phase: "uploading", duplicateOf: possible_duplicate_of?.file_name ?? null });
    const sent = await sendToStorage(upload, file, (p) => update(item.key, { progress: p }));
    if (!sent.ok) return fail(uploadMessage(sent.problem));
    update(item.key, { phase: "scanning", progress: 1 });
    const done = await documentsApi.complete(tid, document.id);
    if (!done.ok) {
      return update(item.key, {
        phase: "failed",
        message:
          done.problem.code === "scan_unavailable"
            ? "Uploaded, but the virus scan is busy. It is listed below as “Scan pending”; nobody can open it until it passes."
            : uploadMessage(done.problem),
      });
    }
    update(item.key, { phase: "done", result: done.data, message: null });
  }

  async function addFiles(files: FileList | File[]) {
    if (!tenantId || !canUpload) return;
    const list = Array.from(files);
    if (list.length === 0) return;
    setError(null);
    const items: Item[] = list.map((f) => ({
      key: `u${(counter += 1)}`,
      name: f.name,
      size: f.size,
      phase: "checking",
      progress: 0,
      message: null,
      duplicateOf: null,
      result: null,
    }));
    setQueue((q) => [...items, ...q]);
    setBusy(true);
    // One at a time: predictable for the scanner and clear progress for the user.
    for (const [i, file] of list.entries()) await uploadOne(file, items[i], tenantId);
    setBusy(false);
    setVersion((v) => v + 1);
  }

  async function download(doc: StoredDocument) {
    if (!tenantId) return;
    const res = await documentsApi.downloadLink(tenantId, doc.id);
    if (res.ok) window.location.assign(res.data.url);
    else setError(uploadMessage(res.problem));
  }

  function onDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragging(false);
    if (!busy) void addFiles(e.dataTransfer.files);
  }

  if (tenantId === null) return <Loading />;

  return (
    <div className="space-y-8">
      <PageHeader
        title="Documents"
        description="Upload invoices, receipts, bank statements and other records. Every file is checked for viruses before anyone can open it."
      />
      {error ? <Alert kind="error">{error}</Alert> : null}

      {tenantId === "" ? (
        <Empty title="No client workspace">Documents appear here once your business is onboarded.</Empty>
      ) : (
        <>
          {workspaces.length > 1 ? (
            <label className="block max-w-sm">
              <span className="text-sm font-medium">Workspace</span>
              <select
                value={tenantId}
                onChange={(e) => {
                  setDocs(null);
                  setQueue([]);
                  setTenantId(e.target.value);
                }}
                className="mt-1.5 block w-full rounded-md border border-line bg-surface px-3 py-2.5"
              >
                {workspaces.map((w) => (
                  <option key={w.tenant_id} value={w.tenant_id}>
                    {w.tenant_name}
                  </option>
                ))}
              </select>
            </label>
          ) : null}

          {canUpload ? (
            <Panel title="Upload" description={`${ACCEPTED_TYPES.map((t) => t.label).join(", ")} · up to ${formatBytes(MAX_UPLOAD_BYTES)} each`}>
              <label className="mb-4 block max-w-sm">
                <span className="text-sm font-medium">What are these files?</span>
                <select
                  value={purpose}
                  onChange={(e) => setPurpose(e.target.value as Purpose)}
                  className="mt-1.5 block w-full rounded-md border border-line bg-surface px-3 py-2.5"
                >
                  {(Object.keys(PURPOSE_TEXT) as Purpose[]).map((p) => (
                    <option key={p} value={p}>
                      {PURPOSE_TEXT[p]}
                    </option>
                  ))}
                </select>
              </label>
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  if (!busy) setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={onDrop}
                className={`flex flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed px-6 py-10 text-center transition-colors ${
                  dragging ? "border-brand bg-brand-tint" : "border-line bg-paper"
                }`}
              >
                <p className="font-medium">Drag and drop files here</p>
                <p className="text-sm text-ink-soft">or</p>
                <Button type="button" variant="secondary" disabled={busy} onClick={() => input.current?.click()}>
                  Choose files
                </Button>
                <input
                  ref={input}
                  type="file"
                  multiple
                  accept={ACCEPT_ATTRIBUTE}
                  className="sr-only"
                  aria-label="Choose files to upload"
                  onChange={(e) => {
                    if (e.target.files) void addFiles(e.target.files);
                    e.target.value = "";
                  }}
                />
              </div>

              {queue.length > 0 ? (
                <ul className="mt-5 divide-y divide-line-soft rounded-md border border-line-soft" aria-live="polite">
                  {queue.map((item) => (
                    <li key={item.key} className="px-4 py-3 text-sm">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="min-w-0 break-words font-medium">{item.name}</span>
                        {item.result ? (
                          <Badge tone={TONE[item.result.status]} dot>
                            {STATUS_TEXT[item.result.status]}
                          </Badge>
                        ) : (
                          <Badge tone={item.phase === "failed" ? "fail" : "neutral"}>{PHASE_TEXT[item.phase]}</Badge>
                        )}
                      </div>
                      {item.phase === "uploading" ? (
                        <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-line-soft">
                          <div className="h-full bg-brand transition-all" style={{ width: `${Math.round(item.progress * 100)}%` }} />
                        </div>
                      ) : null}
                      {item.duplicateOf ? (
                        <p className="mt-1 text-warn">The same file was uploaded before as “{item.duplicateOf}”.</p>
                      ) : null}
                      {item.message ? <p className="mt-1 text-ink-soft">{item.message}</p> : null}
                      {item.result ? <ResultNote doc={item.result} hideDuplicate={!!item.duplicateOf} /> : null}
                    </li>
                  ))}
                </ul>
              ) : null}
            </Panel>
          ) : null}

          <Panel title="Your documents" description="Newest first. Only files that passed the virus scan can be opened.">
            {docs === null ? (
              <Loading />
            ) : docs.length === 0 ? (
              <Empty title="No documents yet" />
            ) : (
              <div className="-mx-5 overflow-x-auto">
                <table className="w-full min-w-[640px] text-sm">
                  <thead>
                    <tr className="border-b border-line-soft text-left text-ink-soft">
                      <th className="px-3 py-2 font-medium first:pl-5">File</th>
                      <th className="px-3 py-2 font-medium">Type of record</th>
                      <th className="px-3 py-2 text-right font-medium">Size</th>
                      <th className="px-3 py-2 font-medium">Uploaded</th>
                      <th className="px-3 py-2 font-medium last:pr-5">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {docs.map((d) => (
                      <tr key={d.id} className="border-b border-line-soft align-top last:border-0">
                        <td className="px-3 py-3 break-words first:pl-5">
                          {d.status === "clean" ? (
                            <button type="button" onClick={() => void download(d)} className="text-left font-medium text-brand hover:underline">
                              {d.file_name}
                            </button>
                          ) : (
                            <span className="font-medium">{d.file_name}</span>
                          )}
                          <ResultNote doc={d} />
                        </td>
                        <td className="px-3 py-3">{PURPOSE_TEXT[d.purpose]}</td>
                        <td className="px-3 py-3 text-right whitespace-nowrap tabular-nums">{formatBytes(d.size_bytes)}</td>
                        <td className="px-3 py-3 whitespace-nowrap">{formatDateTime(d.created_at)}</td>
                        <td className="px-3 py-3 whitespace-nowrap last:pr-5">
                          <Badge tone={TONE[d.status]} dot>
                            {STATUS_TEXT[d.status]}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </>
      )}
    </div>
  );
}

function ResultNote({ doc, hideDuplicate = false }: { doc: StoredDocument; hideDuplicate?: boolean }) {
  if (doc.status === "quarantined") {
    return (
      <p className="mt-1 text-fail">
        Blocked by the virus scan{doc.scan_signature ? ` (${doc.scan_signature})` : ""}. It cannot be opened. Please check the
        original on your computer.
      </p>
    );
  }
  if (doc.status === "rejected" && doc.reject_message) return <p className="mt-1 text-fail">{doc.reject_message}</p>;
  if (doc.status === "scan_failed") return <p className="mt-1 text-warn">The virus scan has not finished. It cannot be opened yet.</p>;
  if (doc.duplicate_of && !hideDuplicate) return <p className="mt-1 text-ink-soft">Same file as an earlier upload.</p>;
  return null;
}
