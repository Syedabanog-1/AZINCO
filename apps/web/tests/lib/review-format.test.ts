import { describe, expect, it } from "vitest";
import { formatAmount, formatDate, isZero, parseCsv } from "@/lib/review/format";

describe("formatAmount (exact, string-only)", () => {
  it.each([
    ["525000.0000", "525,000.00"],
    ["0.0000", "0.00"],
    ["0.1250", "0.125"],
    ["1234567.8900", "1,234,567.89"],
    ["9999999999999999.9999", "9,999,999,999,999,999.9999"],
    ["100", "100.00"],
    ["000123.5", "123.50"],
  ])("%s -> %s", (input, out) => expect(formatAmount(input)).toBe(out));

  it("leaves anything that is not a plain amount untouched", () => {
    expect(formatAmount("-5")).toBe("-5");
    expect(formatAmount("1e5")).toBe("1e5");
  });

  it("never loses precision beyond what a float could hold", () => {
    expect(formatAmount("12345678901234567.0001")).toBe("12,345,678,901,234,567.0001");
  });
});

describe("isZero", () => {
  it.each(["0", "0.0000", "000.00"])("%s is zero", (v) => expect(isZero(v)).toBe(true));
  it.each(["0.0001", "10", "1.0"])("%s is not zero", (v) => expect(isZero(v)).toBe(false));
});

describe("parseCsv", () => {
  it("reads quoted fields with commas, quotes and CRLF", () => {
    const text = '\uFEFFCode,Name,Debit\r\n1000,"Bank, main","500,000.00"\r\n2000,"He said ""hi""",\r\n';
    expect(parseCsv(text)).toEqual([
      ["Code", "Name", "Debit"],
      ["1000", "Bank, main", "500,000.00"],
      ["2000", 'He said "hi"', ""],
    ]);
  });

  it("skips blank rows and keeps a last row without a newline", () => {
    expect(parseCsv("a,b\n\n,\nc,d")).toEqual([
      ["a", "b"],
      ["c", "d"],
    ]);
  });

  it("stops at maxRows", () => {
    expect(parseCsv("1\n2\n3\n", 2)).toEqual([["1"], ["2"]]);
  });
});

describe("formatDate", () => {
  it("formats an ISO date without shifting the day", () => {
    expect(formatDate("2026-07-01")).toBe("01 Jul 2026");
  });
});
