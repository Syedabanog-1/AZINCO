"""Parse official sanctions list files into list entries (Phase 1 Step 1.3d, ADR-0023).

* UN Security Council Consolidated List, XML (`consolidated.xml`): one entry per INDIVIDUAL
  or ENTITY; names from FIRST_NAME .. FOURTH_NAME and every alias.
* UK Sanctions List (FCDO), CSV (`UK-Sanctions-List.csv`): one row per name and address; rows are
  grouped by `Unique ID`; names are `Name 1` .. `Name 5` followed by `Name 6` (surname or entity
  name). Ships are not screened (AZINCO screens clients and the people behind them).

The XML parser is `defusedxml`, which refuses entity-expansion and external-entity attacks. A
file that does not look like the expected list is refused, never partly imported.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal
from xml.etree.ElementTree import Element

from defusedxml.ElementTree import fromstring

EntryType = Literal["individual", "entity"]


class SanctionsFileError(ValueError):
    """The file is not a list file of the expected format."""


@dataclass
class ListEntry:
    external_ref: str
    entry_type: EntryType
    primary_name: str
    names: list[str] = field(default_factory=list)
    reference: str | None = None
    regime: str | None = None
    listed_on: date | None = None
    dates_of_birth: list[str] = field(default_factory=list)
    nationalities: list[str] = field(default_factory=list)


@dataclass
class ParsedList:
    source: str
    generated_on: date
    entries: list[ListEntry]
    # Designations that could not be screened by name (reported by the importer, never hidden).
    skipped: list[str] = field(default_factory=list)


def _text(el: Element | None) -> str:
    return " ".join((el.text or "").split()) if el is not None else ""


def _add(names: list[str], name: str) -> None:
    clean = " ".join(name.split())
    if clean and clean.casefold() not in {n.casefold() for n in names}:
        names.append(clean)


def _iso_date(value: str) -> date | None:
    """The UN file writes dates as `YYYY-MM-DD`, sometimes with a zone (`2015-07-01-04:00`)."""
    try:
        return date.fromisoformat(value[:10]) if len(value) >= 10 else None
    except ValueError:
        return None


def parse_un_xml(raw: bytes) -> ParsedList:
    try:
        root = fromstring(raw)
    except Exception as exc:  # defusedxml raises several types; all mean "refuse the file"
        raise SanctionsFileError(f"the UN file is not valid XML: {exc}") from exc
    if root.tag != "CONSOLIDATED_LIST":
        raise SanctionsFileError("the UN file does not start with CONSOLIDATED_LIST")
    stamp = root.get("dateGenerated", "")
    try:
        generated = datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise SanctionsFileError("the UN file has no valid dateGenerated") from exc

    entries: list[ListEntry] = []
    for kind, group, alias_tag in (
        ("individual", "INDIVIDUALS", "INDIVIDUAL_ALIAS"),
        ("entity", "ENTITIES", "ENTITY_ALIAS"),
    ):
        parent = root.find(group)
        if parent is None:
            raise SanctionsFileError(f"the UN file has no {group} section")
        for item in parent:
            ref = _text(item.find("DATAID"))
            parts = [
                _text(item.find(t))
                for t in ("FIRST_NAME", "SECOND_NAME", "THIRD_NAME", "FOURTH_NAME")
            ]
            primary = " ".join(p for p in parts if p)
            if not ref or not primary:
                raise SanctionsFileError(f"a UN {kind} has no DATAID or name")
            names: list[str] = []
            _add(names, primary)
            for alias in item.findall(alias_tag):
                _add(names, _text(alias.find("ALIAS_NAME")))
            listed = _text(item.find("LISTED_ON"))
            dobs = []
            for d in item.findall("INDIVIDUAL_DATE_OF_BIRTH"):
                value = _text(d.find("DATE")) or _text(d.find("YEAR"))
                if value:
                    dobs.append(value)
            entries.append(
                ListEntry(
                    external_ref=ref,
                    entry_type=kind,  # type: ignore[arg-type]
                    primary_name=primary,
                    names=names,
                    reference=_text(item.find("REFERENCE_NUMBER")) or None,
                    regime=_text(item.find("UN_LIST_TYPE")) or None,
                    listed_on=_iso_date(listed),
                    dates_of_birth=dobs,
                    nationalities=[_text(v) for v in item.findall("NATIONALITY/VALUE") if _text(v)],
                )
            )
    if not entries:
        raise SanctionsFileError("the UN file has no entries")
    return ParsedList("un_consolidated", generated, entries)


UK_REQUIRED = (
    "Unique ID",
    "Name 1",
    "Name 2",
    "Name 3",
    "Name 4",
    "Name 5",
    "Name 6",
    "Name type",
    "Regime Name",
    "Designation Type",
    "Date Designated",
    "D.O.B",
    "Nationality(/ies)",
)
_REPORT_DATE = re.compile(r"^Report Date:\s*(\d{1,2}-[A-Za-z]{3}-\d{4})\s*$")


def _uk_date(value: str) -> date | None:
    try:
        return datetime.strptime(value.strip(), "%d/%m/%Y").date()  # noqa: DTZ007 - a date
    except ValueError:
        return None


def parse_uk_csv(raw: bytes) -> ParsedList:
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SanctionsFileError("the UK file is not UTF-8 text") from exc
    stream = io.StringIO(content, newline="")
    match = _REPORT_DATE.match(stream.readline())
    if match is None:
        raise SanctionsFileError("the UK file does not start with 'Report Date:'")
    generated = datetime.strptime(match.group(1), "%d-%b-%Y").date()  # noqa: DTZ007 - a date
    reader = csv.DictReader(stream)
    missing = [c for c in UK_REQUIRED if c not in (reader.fieldnames or [])]
    if missing:
        raise SanctionsFileError(f"the UK file has no column(s) {missing}")

    by_id: dict[str, ListEntry] = {}
    for row in reader:
        kind = row["Designation Type"].strip().lower()
        if kind not in ("individual", "entity"):
            continue  # ships
        uid = row["Unique ID"].strip()
        if not uid:
            raise SanctionsFileError("a UK row has no Unique ID")
        name = " ".join(
            p.strip() for p in (row[f"Name {i}"] for i in (1, 2, 3, 4, 5, 6)) if p and p.strip()
        )
        entry = by_id.get(uid)
        if entry is None:
            entry = ListEntry(external_ref=uid, entry_type=kind, primary_name="")  # type: ignore[arg-type]
            entry.regime = row["Regime Name"].strip() or None
            entry.reference = (row.get("UN Reference Number") or "").strip() or None
            entry.listed_on = _uk_date(row["Date Designated"])
            by_id[uid] = entry
        if name:
            if row["Name type"].strip().lower() == "primary name" and not entry.primary_name:
                entry.primary_name = name
            _add(entry.names, name)
        dob = row["D.O.B"].strip()
        if dob and dob not in entry.dates_of_birth:
            entry.dates_of_birth.append(dob)
        for nat in row["Nationality(/ies)"].split(","):
            nat = nat.strip()
            if nat and nat not in entry.nationalities:
                entry.nationalities.append(nat)
    entries = []
    skipped: list[str] = []
    for entry in by_id.values():
        if not entry.names:
            skipped.append(entry.external_ref)
            continue
        entry.primary_name = entry.primary_name or entry.names[0]
        entries.append(entry)
    if not entries:
        raise SanctionsFileError("the UK file has no individuals or entities")
    return ParsedList("uk_sanctions_list", generated, entries, skipped)


PARSERS = {"un_xml": parse_un_xml, "uk_csv": parse_uk_csv}
