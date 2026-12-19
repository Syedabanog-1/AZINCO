"""Build the next chart-of-accounts version from the previous one plus a change file (ADR-0017).

    python rule-packs/coa/derive_version.py rule-packs/coa/master/v1 rule-packs/coa/master/v2

Reads `<new>/changes.json`, copies the previous workbook, inserts the new accounts after the codes
named in `after` (keeping the row style), applies account-name changes, updates posting notes,
(re)builds the "Profile Accounts" sheet and its Setup Guide step, and saves
`<new>/source/General_Chart_of_Accounts.xlsx`.
The workbook is the client-facing reference: it carries no change log. The change log and its
reasons stay in `changes.json` and ADR-0017; approval is recorded in `template.json`.
Then run `import_xlsx.py <new>` to export `accounts.csv`. Existing accounts are never re-coded or
re-classed; a name change keeps the code, class and normal side, so a client on the previous
version still maps one-to-one.
Needs openpyxl.
"""

from __future__ import annotations

import json
import sys
from copy import copy
from pathlib import Path

from openpyxl import load_workbook

SHEET = "Master COA"
WORKBOOK = "General_Chart_of_Accounts.xlsx"


def _row_of(ws, code: str) -> int:  # type: ignore[no-untyped-def]
    for r in range(1, ws.max_row + 1):
        if str(ws.cell(r, 1).value) == code:
            return r
    raise SystemExit(f"code {code} not found")


def _copy_style(src, dst) -> None:  # type: ignore[no-untyped-def]
    dst.font, dst.fill, dst.border = copy(src.font), copy(src.fill), copy(src.border)
    dst.alignment, dst.number_format = copy(src.alignment), src.number_format


def _profile_sheet(wb, master, rules: dict[str, object]) -> None:  # type: ignore[no-untyped-def]
    guide = wb["Setup Guide"]
    names = {str(r[0].value): str(r[1].value) for r in master.iter_rows(min_row=6) if r[0].value}

    def accounts(codes: list[str]) -> str:
        return "; ".join(f"{c} {names[c]}" for c in codes) or "None beyond Core"

    rows: list[tuple[str, str, str]] = []
    labels = {
        "sole_proprietor": "Sole proprietor",
        "company": "Company",
        "partnership": "Partnership",
    }
    for key, codes in rules["entity_type"].items():  # type: ignore[attr-defined]
        rows.append(("Entity type", labels.get(key, key), accounts(codes)))
    rows.append(("Sales-tax registration", "Registered", accounts(rules["sales_tax_registered"])))  # type: ignore[arg-type]
    business = {
        "shop": "Retail shop",
        "factory": "Factory",
        "mall": "Mall / property",
        "corporate": "Corporate",
        "other": "Other",
    }
    for key, codes in rules["business_type"].items():  # type: ignore[attr-defined]
        rows.append(("Business type", business.get(key, key), accounts(codes)))

    if "Profile Accounts" in wb.sheetnames:
        del wb["Profile Accounts"]
    sheet = wb.create_sheet("Profile Accounts")
    sheet.sheet_view.showGridLines = False
    for col, width in zip("ABC", (25, 22, 90), strict=True):
        sheet.column_dimensions[col].width = width
    _copy_style(guide["A2"], sheet["A2"])
    sheet["A2"] = "Accounts by client profile"
    _copy_style(guide["A3"], sheet["A3"])
    sheet["A3"] = (
        "Added at onboarding on top of the Core accounts, from the client's entity type, "
        "sales-tax registration and business type."
    )
    for col, text in zip("ABC", ("Profile", "When", "Accounts added"), strict=True):
        _copy_style(guide["A5"], sheet[f"{col}5"])
        sheet[f"{col}5"] = text
    for i, (profile, when, codes) in enumerate(rows, start=6):
        for col, text in zip("ABC", (profile, when, codes), strict=True):
            _copy_style(guide["B6"] if col == "C" else guide["A6"], sheet[f"{col}{i}"])
            sheet[f"{col}{i}"] = text

    steps = (str(guide[f"A{r}"].value or "") for r in range(1, guide.max_row + 1))
    if any(s.endswith("Add profile accounts") for s in steps):
        return
    step = guide.max_row + 1
    for col in "AB":
        _copy_style(guide[f"{col}{step - 1}"], guide[f"{col}{step}"])
    guide[f"A{step}"] = f"{step - 5}. Add profile accounts"
    guide[f"B{step}"] = (
        "At onboarding, the accounts listed in Profile Accounts for the client's entity type, "
        "sales-tax registration and business type are added on top of Core. Confirm them with the "
        "client's records before posting."
    )


def main(old_dir: Path, new_dir: Path) -> None:
    changes = json.loads((new_dir / "changes.json").read_text("utf-8"))
    wb = load_workbook(old_dir / "source" / WORKBOOK)
    ws = wb[SHEET]
    table = next(iter(ws.tables.values()))
    for change in changes.get("new_accounts", []):
        if any(str(ws.cell(r, 1).value) == change["row"][0] for r in range(1, ws.max_row + 1)):
            raise SystemExit(f"code {change['row'][0]} already exists")
        at = _row_of(ws, change["after"])
        ws.insert_rows(at + 1)
        for col, value in enumerate(change["row"], start=1):
            cell = ws.cell(at + 1, col, value or None)
            src = ws.cell(at, col)
            cell.font, cell.fill, cell.border = copy(src.font), copy(src.fill), copy(src.border)
            cell.alignment, cell.number_format = copy(src.alignment), src.number_format
        first, last = table.ref.split(":")
        col_letters = "".join(ch for ch in last if ch.isalpha())
        table.ref = f"{first}:{col_letters}{int(''.join(ch for ch in last if ch.isdigit())) + 1}"
        if table.autoFilter is not None:
            table.autoFilter.ref = table.ref
    for item in changes.get("renames", []):
        row = _row_of(ws, item["code"])
        if ws.cell(row, 2).value != item["from"]:
            found = ws.cell(row, 2).value
            raise SystemExit(f"{item['code']}: name is {found!r}, not {item['from']!r}")
        ws.cell(row, 2, item["to"])
    for item in changes.get("posting_notes", []):
        ws.cell(_row_of(ws, item["code"]), 10, item["note"])
    count = sum(1 for r in range(1, ws.max_row + 1) if str(ws.cell(r, 1).value or "").isdigit())
    ws["A3"] = (
        f"{count} standard codes for bookkeeping and audit. Filter Setup to start with Core "
        "accounts and enable others as needed."
    )

    rules = changes.get("onboarding_rules")
    if rules:
        _profile_sheet(wb, ws, rules)

    out = new_dir / "source" / WORKBOOK
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"{count} accounts -> {out}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]), Path(sys.argv[2]))
