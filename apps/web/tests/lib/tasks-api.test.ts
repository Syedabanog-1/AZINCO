import { describe, expect, it } from "vitest";
import {
  formatMoney,
  isDecimal,
  type QuoteForm,
  quoteBody,
  quoteProblems,
  stageIndex,
  taskProblems,
} from "@/lib/tasks/api";

const Q: QuoteForm = {
  pricing_model: "per_document",
  lines: [{ description: "Documents processed", quantity: "120", unit_price: "150.50" }],
  document_count: "120",
  bank_accounts: "1",
  entities: "1",
  backlog_months: "0",
  foreign_currency: false,
  payroll: false,
  inventory: false,
  rush: false,
  includes: "Bookkeeping for July 2026.",
  requote_triggers: "More than 150 documents.",
  valid_until: "2027-01-15",
  change_request_id: null,
};

describe("tasks helpers", () => {
  it("formats API decimals without changing the digits", () => {
    expect(formatMoney("23060.00", "PKR")).toBe("PKR 23,060.00");
    expect(formatMoney("1234567.50", "GBP")).toBe("GBP 1,234,567.50");
    expect(formatMoney("5.00", "PKR")).toBe("PKR 5.00");
  });

  it("accepts plain decimals only", () => {
    expect(isDecimal("150.50")).toBe(true);
    expect(isDecimal("120")).toBe(true);
    for (const bad of ["", "1e3", "-5", "1.", ".5", "1.23456", "1,000", "1.2.3"]) expect(isDecimal(bad)).toBe(false);
  });

  it("checks a quote form and sends decimals as text", () => {
    expect(quoteProblems(Q)).toEqual([]);
    expect(quoteProblems({ ...Q, lines: [{ description: "x", quantity: "a", unit_price: "" }] })).toEqual([
      "Line 1: describe it.",
      "Line 1: the quantity is a number.",
      "Line 1: the unit price is a number.",
    ]);
    expect(quoteProblems({ ...Q, requote_triggers: "short" })).toContain(
      "Say what triggers a re-quote (at least 10 characters).",
    );
    const body = quoteBody(Q) as { lines: { unit_price: string }[]; factors: { document_count: number } };
    expect(body.lines[0]?.unit_price).toBe("150.50");
    expect(body.factors.document_count).toBe(120);
  });

  it("checks a task against the engagement period", () => {
    const eng = {
      id: "e",
      services: ["bookkeeping" as const],
      period_start: "2026-07-01",
      period_end: "2027-06-30",
      payment_model: "advance_balance" as const,
      payment_model_title: "Advance and balance",
      delivery_mode_title: "Mode B",
      fee_currency: "PKR",
    };
    const t = { title: "July", services: ["bookkeeping" as const], period_start: "2026-07-01", period_end: "2026-07-31", deadline: null, priority: "normal" as const };
    expect(taskProblems(t, eng)).toEqual([]);
    expect(taskProblems({ ...t, period_end: "2027-07-31" }, eng)).toEqual(["The engagement covers 2026-07-01 to 2027-06-30."]);
    expect(taskProblems({ ...t, title: "J", services: [] }, eng)).toHaveLength(2);
  });

  it("maps states to the client's five stages", () => {
    expect(stageIndex("draft")).toBe(0);
    expect(stageIndex("engagement_confirmed")).toBe(1);
    expect(stageIndex("awaiting_client_info")).toBe(2);
    expect(stageIndex("in_review")).toBe(3);
    expect(stageIndex("pending_payment")).toBe(4);
    expect(stageIndex("disputed")).toBe(-1);
  });
});
