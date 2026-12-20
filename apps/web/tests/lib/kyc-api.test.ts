import { describe, expect, it } from "vitest";
import {
  basisLabel,
  datesNeeded,
  escalationLabel,
  isPercent,
  type PartyInput,
  partyProblems,
  problemLines,
  ROLES_FOR_TYPE,
} from "@/lib/kyc/api";

const base: PartyInput = {
  party_kind: "person",
  full_name: "Amna Qirvaleth",
  roles: ["director"],
  ownership_percent: null,
  has_control: false,
  nationality: null,
};

describe("party form checks (mirror the API, which checks again)", () => {
  it("accepts a valid director", () => {
    expect(partyProblems(base, "private_company")).toEqual([]);
  });

  it("refuses a role that does not fit the client type", () => {
    expect(partyProblems({ ...base, roles: ["partner"] }, "private_company")[0]).toMatch(/does not apply/);
  });

  it("refuses an organisation that is not an owner, or has control", () => {
    const org: PartyInput = { ...base, party_kind: "organisation", roles: ["director"], has_control: true };
    const problems = partyProblems(org, null);
    expect(problems.some((p) => p.includes("only be an owner"))).toBe(true);
    expect(problems.some((p) => p.includes("individuals only"))).toBe(true);
  });

  it.each(["101", "-5", "12.34567", "abc"])("refuses ownership %s", (pct) => {
    expect(partyProblems({ ...base, roles: ["shareholder"], ownership_percent: pct }, null).length).toBe(1);
  });

  it("records ownership for owners only", () => {
    expect(partyProblems({ ...base, ownership_percent: "10" }, null)[0]).toMatch(/owners only/);
    expect(partyProblems({ ...base, roles: ["shareholder"], ownership_percent: "25.5" }, null)).toEqual([]);
  });

  it("needs a two-letter nationality and a name", () => {
    expect(partyProblems({ ...base, nationality: "pak" }, null)).toHaveLength(1);
    expect(partyProblems({ ...base, full_name: " ", roles: [] }, null)).toHaveLength(2);
  });

  it("every client type accepts an authorised signatory", () => {
    for (const roles of Object.values(ROLES_FOR_TYPE)) expect(roles).toContain("authorised_signatory");
  });
});

describe("reviewer helpers", () => {
  it("asks for the right date when verifying", () => {
    expect(datesNeeded("identity")).toEqual({ issued: false, expires: true });
    expect(datesNeeded("registry_extract")).toEqual({ issued: true, expires: false });
    expect(datesNeeded("proof_of_address")).toEqual({ issued: true, expires: false });
    expect(datesNeeded(null)).toEqual({ issued: false, expires: false });
  });

  it("reads the API's per-item problems", () => {
    expect(
      problemLines({ errors: [{ message: "a company has at least one director" }, { msg: "field required" }, {}] }),
    ).toEqual(["a company has at least one director", "field required"]);
    expect(problemLines({})).toEqual([]);
  });

  it("labels escalations, known or not", () => {
    expect(escalationLabel("foreign_pep")).toBe("Foreign politically exposed person");
    expect(escalationLabel("new_code_here")).toBe("new code here");
  });
});

describe("isPercent", () => {
  it.each(["0", "25", "100", "33.3333", "0.5"])("accepts %s", (v) => expect(isPercent(v)).toBe(true));
  it.each(["", "100.01", "1000", "1.", ".5", "1.23456", "1.2.3", "1e2", " 5"])("refuses %s", (v) =>
    expect(isPercent(v)).toBe(false),
  );
});

describe("basisLabel", () => {
  it.each([
    ["always", "Always needed"],
    ["role:beneficial_owner,director", "Needed as beneficial owner, director"],
    ["sales_tax_registered=true", "Needed: sales tax / VAT registration declared"],
    ["income_tax_registered=pending", "Pending: income tax registration applied for"],
    ["firm_registered=false", "Not needed: no firm registration"],
  ])("%s", (basis, text) => expect(basisLabel(basis)).toBe(text));
});
