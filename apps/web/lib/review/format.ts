/**
 * Display helpers for the reviewer workspace.
 *
 * Amounts arrive from the API as exact decimal strings ("525000.0000"). They are formatted by
 * string handling only, never converted to a JavaScript number, so no figure is ever rounded or
 * changed on screen (AZINCO principle: money is exact; the browser does no arithmetic on it).
 */

const DIGITS = /^\d+$/;

/** Split "123.4500" into ["123", "4500"]; null unless it is a plain non-negative decimal. */
function parts(value: string): [string, string] | null {
  const text = value.trim();
  const dot = text.indexOf(".");
  const whole = dot === -1 ? text : text.slice(0, dot);
  const fraction = dot === -1 ? "" : text.slice(dot + 1);
  if (!DIGITS.test(whole) || (dot !== -1 && !DIGITS.test(fraction))) return null;
  return [whole, fraction];
}

function group(whole: string): string {
  let digits = whole;
  while (digits.length > 1 && digits.startsWith("0")) digits = digits.slice(1);
  const out: string[] = [];
  for (let end = digits.length; end > 0; end -= 3) out.unshift(digits.slice(Math.max(0, end - 3), end));
  return out.join(",");
}

/** "525000.0000" -> "525,000.00"; "0.1250" -> "0.125"; keeps every significant decimal. */
export function formatAmount(value: string): string {
  const split = parts(value);
  if (!split) return value;
  const [whole, fraction] = split;
  let decimals = fraction;
  while (decimals.endsWith("0")) decimals = decimals.slice(0, -1);
  if (decimals.length < 2) decimals = decimals.padEnd(2, "0");
  return `${group(whole)}.${decimals}`;
}

/** True when the exact decimal string is zero ("0", "0.0000"). */
export function isZero(value: string): boolean {
  const split = parts(value);
  return split !== null && /^0+$/.test(split[0]) && (split[1] === "" || /^0+$/.test(split[1]));
}

/**
 * Minimal RFC 4180 CSV reader for showing an uploaded file as a table. Handles quoted fields,
 * doubled quotes, commas and line breaks inside quotes, CRLF, and a leading byte-order mark. The
 * result is only displayed as text (React escapes it); it is never evaluated.
 */
export function parseCsv(text: string, maxRows = 1000): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  const src = text.replace(/^\uFEFF/, "");
  for (let i = 0; i < src.length; i += 1) {
    const ch = src[i];
    if (quoted) {
      if (ch === '"') {
        if (src[i + 1] === '"') {
          field += '"';
          i += 1;
        } else quoted = false;
      } else field += ch;
      continue;
    }
    if (ch === '"') quoted = true;
    else if (ch === ",") {
      row.push(field);
      field = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && src[i + 1] === "\n") i += 1;
      row.push(field);
      field = "";
      if (row.some((c) => c !== "")) rows.push(row);
      row = [];
      if (rows.length >= maxRows) return rows;
    } else field += ch;
  }
  row.push(field);
  if (row.some((c) => c !== "")) rows.push(row);
  return rows;
}

export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
}

export function formatDate(iso: string): string {
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });
}
