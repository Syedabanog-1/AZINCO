/**
 * Exact amounts for the edit preview, as BigInt counts of 0.0001 (the ledger's NUMERIC(20,4)).
 *
 * The browser never uses floating point for money. These totals are a preview only: the server
 * checks every edit again in Python with Decimal before anything is written.
 */

const SCALE = 4;
const ZERO = BigInt(0);
const BASE = BigInt(10) ** BigInt(SCALE);
const DIGITS = /^\d+$/;

/** Parse "1,250.5" / "1250.50" into units; null when it is not a plain non-negative amount. */
export function toUnits(text: string): bigint | null {
  const clean = text.trim().replaceAll(",", "");
  if (clean === "") return ZERO;
  const parts = clean.split(".");
  if (parts.length > 2) return null;
  const [whole, fraction = ""] = parts;
  if (!DIGITS.test(whole) || whole.length > 16) return null;
  if (parts.length === 2 && (!DIGITS.test(fraction) || fraction.length > SCALE)) return null;
  return BigInt(whole) * BASE + BigInt(fraction.padEnd(SCALE, "0"));
}

/** Units back to the API's exact string form, e.g. 12500000n -> "1250.0000". */
export function fromUnits(units: bigint): string {
  const negative = units < ZERO;
  const abs = negative ? -units : units;
  const whole = abs / BASE;
  const fraction = (abs % BASE).toString().padStart(SCALE, "0");
  return `${negative ? "-" : ""}${whole}.${fraction}`;
}

/** The amount as the API expects it (no thousands separators), or null if invalid. */
export function normalise(text: string): string | null {
  const units = toUnits(text);
  return units === null ? null : fromUnits(units);
}

export const ZERO_UNITS = ZERO;
