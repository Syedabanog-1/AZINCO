"""Compare a received chart-of-accounts workbook with a published version (ADR-0017).

    python rule-packs/coa/compare_workbook.py rule-packs/coa/master/v2 path/to/received.xlsx

Prints every difference, cell by cell, for each sheet (accounts keyed by GL code, other sheets by
row), then the result of the template rules on the received "Master COA" sheet: a received edit
that breaks a rule (for example a class outside its code range) is reported here, before anyone
builds a new version from it. Exit status 0 = no differences, 1 = differences found, 2 = the
received workbook breaks a template rule. Nothing is written. Needs openpyxl.
"""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

from openpyxl import load_workbook  # type: ignore[import-untyped]

SHEET = "Master COA"
COLUMNS = (
    "GL code",
    "Account name",
    "Class",
    "Account group",
    "Statement section",
    "Suggested reporting line",
    "Normal side",
    "Setup",
    "Audit lead",
    "Posting note",
)
RANGE = {
    "1": {"Assets"},
    "2": {"Liabilities", "Clearing"},
    "3": {"Equity"},
    "4": {"Revenue"},
    "5": {"Cost of revenue"},
    "6": {"Operating expenses"},
    "7": {"Other income and expenses"},
    "8": {"Income tax"},
    "9": {"Memorandum"},
}
SECTION = {
    "Assets": {"Current assets", "Non-current assets"},
    "Liabilities": {"Current liabilities", "Non-current liabilities"},
    "Clearing": {"Temporary control"},
    "Equity": {"Equity"},
    "Memorandum": {"Off-ledger"},
}


def _sheets(path: Path) -> dict[str, list[tuple[str, ...]]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    return {
        ws.title: [
            tuple("" if v is None else str(v).strip() for v in row)
            for row in ws.iter_rows(values_only=True)
        ]
        for ws in wb
    }


def _accounts(rows: list[tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    started = False
    for row in rows:
        if row and row[0] == COLUMNS[0]:
            started = True
            continue
        if started and row and row[0]:
            out[row[0]] = row[: len(COLUMNS)]
    return out


def compare(old: Path, new: Path) -> tuple[list[str], list[str]]:
    a, b = _sheets(old), _sheets(new)
    diffs: list[str] = []
    for name in sorted(set(a) - set(b)):
        diffs.append(f"sheet removed: {name}")
    for name in sorted(set(b) - set(a)):
        diffs.append(f"sheet added: {name}")
    for name in sorted(set(a) & set(b)):
        if name == SHEET:
            oa, ob = _accounts(a[name]), _accounts(b[name])
            for code in sorted(set(oa) - set(ob)):
                diffs.append(f"{name}: account removed {code} {oa[code][1]}")
            for code in sorted(set(ob) - set(oa)):
                diffs.append(f"{name}: account added {code} {ob[code][1]}")
            for code in sorted(set(oa) & set(ob)):
                for col, x, y in zip(COLUMNS, oa[code], ob[code], strict=False):
                    if x != y:
                        diffs.append(f"{name}: {code} {col}: {x!r} -> {y!r}")
        elif a[name] != b[name]:
            for i, (old_row, new_row) in enumerate(zip(a[name], b[name], strict=False), start=1):
                if old_row != new_row:
                    diffs.append(f"{name}: row {i} changed")
            if len(a[name]) != len(b[name]):
                diffs.append(f"{name}: {len(a[name])} -> {len(b[name])} rows")
    rules: list[str] = []
    for code, row in _accounts(b.get(SHEET, [])).items():
        cls, section, side = row[2], row[4], row[6]
        if code[:1] in RANGE and cls not in RANGE[code[:1]]:
            rules.append(f"{code}: class {cls!r} is outside code range {code[:1]}xxxx")
        if cls in SECTION and section not in SECTION[cls]:
            rules.append(f"{code}: statement section {section!r} does not fit class {cls!r}")
        if cls in {"Assets", "Liabilities"} and side not in {"Dr", "Cr"}:
            rules.append(f"{code}: normal side {side!r} not allowed for {cls!r}")
    return diffs, rules


def main(version_dir: Path, received: Path) -> int:
    diffs, rules = compare(version_dir / "source" / "General_Chart_of_Accounts.xlsx", received)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    for line in diffs:
        writer.writerow(["difference", line])
    for line in rules:
        writer.writerow(["rule", line])
    print(out.getvalue() or "no differences", end="" if out.getvalue() else "\n")
    return 2 if rules else 1 if diffs else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
