"""Convert the Founder-provided chart-of-accounts workbook into `accounts.csv` (ADR-0017).

    python rule-packs/coa/import_xlsx.py rule-packs/coa/master/v1

Reads `source/General_Chart_of_Accounts.xlsx` (sheet "Master COA", header row "GL code"), writes
`accounts.csv` with the same columns in the same order, and prints the workbook's SHA-256 for
`template.json`. The workbook is the record of what was provided; `accounts.csv` is what code
reads. Re-run only when a new workbook version is provided - never edit `accounts.csv` by hand.
Needs openpyxl (`pip install openpyxl`).
"""

from __future__ import annotations

import csv
import hashlib
import sys
from pathlib import Path

from openpyxl import load_workbook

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


def main(version_dir: Path) -> None:
    source = version_dir / "source" / "General_Chart_of_Accounts.xlsx"
    sheet = load_workbook(source, read_only=True, data_only=True)[SHEET]
    rows = iter(sheet.iter_rows(values_only=True))
    for row in rows:
        if row and row[0] == COLUMNS[0]:
            if tuple(row[: len(COLUMNS)]) != COLUMNS:
                raise SystemExit(f"unexpected header: {row}")
            break
    else:
        raise SystemExit("header row 'GL code' not found")
    out = version_dir / "accounts.csv"
    count = 0
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(COLUMNS)
        for row in rows:
            if row[0] is None:
                continue
            writer.writerow(["" if v is None else str(v).strip() for v in row[: len(COLUMNS)]])
            count += 1
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    print(f"{count} accounts -> {out}")
    print(f"source sha256: {digest}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]))
