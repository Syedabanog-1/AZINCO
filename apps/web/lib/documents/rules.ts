// Upload rules shown and pre-checked in the browser (Step 1.2, ADR-0019).
// The API and the database enforce the same rules; these checks only save the user a round trip.

export type AcceptedType = { contentType: string; extensions: readonly string[]; label: string };

export const ACCEPTED_TYPES: readonly AcceptedType[] = [
  { contentType: "application/pdf", extensions: [".pdf"], label: "PDF" },
  { contentType: "image/png", extensions: [".png"], label: "PNG" },
  { contentType: "image/jpeg", extensions: [".jpg", ".jpeg"], label: "JPEG" },
  { contentType: "image/tiff", extensions: [".tif", ".tiff"], label: "TIFF" },
  { contentType: "text/csv", extensions: [".csv"], label: "CSV" },
  {
    contentType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    extensions: [".xlsx"],
    label: "Excel (.xlsx)",
  },
];

/** [Recommended] default; the API's AZINCO_UPLOAD_MAX_BYTES is the authority. */
export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

/** Value for an <input type="file" accept="..."> attribute. */
export const ACCEPT_ATTRIBUTE = ACCEPTED_TYPES.flatMap((t) => [t.contentType, ...t.extensions]).join(",");

function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot).toLowerCase();
}

/**
 * The content type to declare for a file. Browsers leave `file.type` empty for some files (and
 * Windows reports CSV as an Excel type), so the extension decides; the server then checks the
 * file's real bytes against it.
 */
export function contentTypeFor(name: string): string | null {
  const ext = extensionOf(name);
  const match = ACCEPTED_TYPES.find((t) => t.extensions.includes(ext));
  return match ? match.contentType : null;
}

export type PreCheck = { ok: true; contentType: string } | { ok: false; message: string };

export function preCheck(name: string, size: number, maxBytes: number = MAX_UPLOAD_BYTES): PreCheck {
  const contentType = contentTypeFor(name);
  if (!contentType) {
    return { ok: false, message: `Not accepted. Use ${ACCEPTED_TYPES.map((t) => t.label).join(", ")}.` };
  }
  if (size <= 0) return { ok: false, message: "The file is empty." };
  if (size > maxBytes) return { ok: false, message: `Larger than the ${formatBytes(maxBytes)} limit.` };
  return { ok: true, contentType };
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = value >= 10 || Number.isInteger(value) ? 0 : 1;
  return `${value.toFixed(digits)} ${units[unit]}`;
}

/** Lowercase hex SHA-256 of the file, computed in the browser (Web Crypto). */
export async function sha256Hex(data: ArrayBuffer): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", data);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}
