import { describe, expect, it } from "vitest";
import { type Invoice, isOverdue, safeRedirect } from "@/lib/payments/api";

const inv: Invoice = {
  id: "i",
  task_id: "t",
  task_title: "July",
  number: "INV-2026-00001",
  kind: "advance",
  status: "issued",
  currency: "PKR",
  amount: "11530.00",
  issued_at: "2026-12-20T09:00:00Z",
  due_at: "2027-01-03T09:00:00Z",
  paid_at: null,
  paid_with: null,
};

describe("payments helpers", () => {
  it("opens only a provider's https checkout page", () => {
    expect(safeRedirect("https://checkout.stripe.com/c/pay/cs_test_1")).toBe("https://checkout.stripe.com/c/pay/cs_test_1");
    expect(safeRedirect("http://evil.example")).toBeNull();
    expect(safeRedirect("javascript:alert(1)")).toBeNull();
    expect(safeRedirect("not a url")).toBeNull();
    expect(safeRedirect(null)).toBeNull();
  });

  it("knows when an open invoice is overdue", () => {
    expect(isOverdue(inv, new Date("2027-01-02T00:00:00Z"))).toBe(false);
    expect(isOverdue(inv, new Date("2027-01-04T00:00:00Z"))).toBe(true);
    expect(isOverdue({ ...inv, status: "paid" }, new Date("2027-02-01T00:00:00Z"))).toBe(false);
  });
});
