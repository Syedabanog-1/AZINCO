import { describe, expect, it } from "vitest";
import { ACCEPT_ATTRIBUTE, contentTypeFor, formatBytes, MAX_UPLOAD_BYTES, preCheck, sha256Hex } from "@/lib/documents/rules";

describe("document upload rules", () => {
  it.each([
    ["invoice.pdf", "application/pdf"],
    ["Bank May.PDF", "application/pdf"],
    ["receipt.jpeg", "image/jpeg"],
    ["receipt.JPG", "image/jpeg"],
    ["scan.tif", "image/tiff"],
    ["ledger.csv", "text/csv"],
    ["tb.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
  ])("maps %s to %s", (name, type) => expect(contentTypeFor(name)).toBe(type));

  it.each(["setup.exe", "notes.docx", "old.xls", "noextension", "archive.zip", "page.html"])(
    "refuses %s",
    (name) => expect(contentTypeFor(name)).toBeNull(),
  );

  it("checks size before uploading", () => {
    expect(preCheck("a.pdf", 10)).toEqual({ ok: true, contentType: "application/pdf" });
    expect(preCheck("a.pdf", 0).ok).toBe(false);
    expect(preCheck("a.pdf", MAX_UPLOAD_BYTES + 1).ok).toBe(false);
    expect(preCheck("a.exe", 10).ok).toBe(false);
  });

  it("formats sizes for people", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(20 * 1024 * 1024)).toBe("20 MB");
  });

  it("offers only accepted types in the file picker", () => {
    expect(ACCEPT_ATTRIBUTE).toContain(".pdf");
    expect(ACCEPT_ATTRIBUTE).not.toContain(".exe");
  });

  it("computes the same SHA-256 as the server", async () => {
    const data = new TextEncoder().encode("abc");
    expect(await sha256Hex(data.buffer as ArrayBuffer)).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
  });
});
