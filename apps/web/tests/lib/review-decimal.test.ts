import { describe, expect, it } from "vitest";
import { fromUnits, normalise, toUnits } from "@/lib/review/decimal";

describe("exact decimal units", () => {
  it.each([
    ["0", BigInt(0)],
    ["", BigInt(0)],
    ["1", BigInt("10000")],
    ["1250.5", BigInt("12505000")],
    ["1,250.50", BigInt("12505000")],
    ["0.0001", BigInt("1")],
    ["9999999999999999.9999", BigInt("99999999999999999999")],
  ])("toUnits(%s)", (text, units) => expect(toUnits(text)).toBe(units));

  it.each(["-1", "1.23456", "1e3", "abc", "12345678901234567", "1.2.3"])("rejects %s", (text) =>
    expect(toUnits(text)).toBeNull(),
  );

  it("adds without floating-point error", () => {
    // 0.1 + 0.2 is 0.30000000000000004 as floats; in units it is exact.
    const total = (toUnits("0.1") ?? BigInt(0)) + (toUnits("0.2") ?? BigInt(0));
    expect(fromUnits(total)).toBe("0.3000");
  });

  it("formats differences, including negative ones", () => {
    expect(fromUnits(-BigInt("50000000"))).toBe("-5000.0000");
    expect(fromUnits(BigInt(0))).toBe("0.0000");
  });

  it("normalises for the API", () => {
    expect(normalise("125,000")).toBe("125000.0000");
    expect(normalise("x")).toBeNull();
  });
});
