import { describe, expect, it } from "vitest";
import { fieldsFor, letterBlocks, type TermsForm, termsBody, termsProblems } from "@/lib/engagement/api";

const FORM: TermsForm = {
  services: ["bookkeeping"],
  period_start: "2026-07-01",
  period_end: "2027-06-30",
  delivery_mode: "mode_b",
  payment_model: "advance_balance",
  funds_handling: "ledger",
  fee_currency: "PKR",
  advance_percent: "50",
  credit_limit: "",
  monthly_fee: "",
  included_documents: "",
  overage_rate: "",
  notice_days: "30",
  invoice_due_days: "14",
  turnaround_days: "10",
  response_period_days: "7",
  revision_rounds: "1",
};

describe("engagement terms", () => {
  it("accepts a complete advance-and-balance form and sends only its fields", () => {
    expect(termsProblems(FORM)).toEqual([]);
    const body = termsBody(FORM);
    expect(body.advance_percent).toBe("50");
    expect(body).not.toHaveProperty("notice_days");
    expect(body).not.toHaveProperty("credit_limit");
    expect(body.invoice_due_days).toBe(14);
  });

  it("asks for the fields of the chosen payment model", () => {
    expect(fieldsFor("retainer")).toEqual(["monthly_fee", "included_documents", "overage_rate", "notice_days"]);
    const retainer = { ...FORM, payment_model: "retainer" as const };
    const problems = termsProblems(retainer);
    expect(problems).toContain("Monthly fee: enter a number.");
    expect(problems).toContain("Documents included per month: enter a number.");
    const ok = { ...retainer, monthly_fee: "45000", included_documents: "300", overage_rate: "150.25" };
    expect(termsProblems(ok)).toEqual([]);
    expect(termsBody(ok)).toMatchObject({ monthly_fee: "45000", included_documents: 300, notice_days: 30 });
    expect(termsBody(ok)).not.toHaveProperty("advance_percent");
  });

  it.each([
    [{ services: [] }, "Choose at least one service."],
    [{ period_end: "2026-01-01" }, "The period ends before it starts."],
    [{ delivery_mode: "" }, "Choose a delivery mode."],
    [{ fee_currency: "pk" }, "The fee currency is a three-letter code, such as PKR or GBP."],
    [{ advance_percent: "120" }, "Advance (% of the quoted fee): between 0 and 100."],
    [{ advance_percent: "1e3" }, "Advance (% of the quoted fee): enter a number."],
    [{ advance_percent: "12.345" }, "Advance (% of the quoted fee): enter a number."],
    [{ advance_percent: "-5" }, "Advance (% of the quoted fee): enter a number."],
    [{ turnaround_days: "ten" }, "turnaround days: enter a whole number."],
  ] as [Partial<TermsForm>, string][])("explains %o", (change, message) => {
    expect(termsProblems({ ...FORM, ...change })).toContain(message);
  });
});

describe("letter layout", () => {
  it("splits the stored text without changing it", () => {
    const text = [
      "# AZINCO Engagement Letter",
      "",
      "> DRAFT - testing only.",
      "",
      "Client: Synthetic Ltd",
      "",
      "## 1. Scope",
      "",
      "Services:",
      "",
      "- Bookkeeping",
      "- Bank reconciliation",
      "",
      "---",
      "",
      "Closing words.",
    ].join("\n");
    expect(letterBlocks(text)).toEqual([
      { kind: "title", text: "AZINCO Engagement Letter" },
      { kind: "draft", text: "DRAFT - testing only." },
      { kind: "meta", text: "Client: Synthetic Ltd" },
      { kind: "heading", text: "1. Scope" },
      { kind: "paragraph", text: "Services:" },
      { kind: "list", items: ["Bookkeeping", "Bank reconciliation"] },
      { kind: "rule" },
      { kind: "paragraph", text: "Closing words." },
    ]);
  });
});
