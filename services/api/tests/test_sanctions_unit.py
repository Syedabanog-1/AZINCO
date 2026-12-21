"""Sanctions list parsers, screening pack and matching: pure unit tests (Step 1.3d)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from azinco_api.onboarding.coa import rule_packs_dir
from azinco_api.policy.gate import ActivePolicy
from azinco_api.sanctions import router as router_module
from azinco_api.sanctions.parsers import SanctionsFileError, parse_uk_csv, parse_un_xml
from azinco_api.sanctions.screening import (
    ScreeningPack,
    ScreeningPackError,
    best_candidates,
    load_screening_pack,
    normalise,
    parse_screening_pack,
    score,
)
from tests.sanctions_fixtures import BILLION_LAUGHS, UK_CSV, UN_XML


@pytest.fixture(scope="module")
def pack() -> ScreeningPack:
    return load_screening_pack("v1")


# ----------------------------------------------------------------------------- parsers
def test_un_xml_entries_names_and_dates() -> None:
    parsed = parse_un_xml(UN_XML)
    assert parsed.source == "un_consolidated" and parsed.generated_on == date(2026, 12, 18)
    person, firm = parsed.entries
    assert (person.external_ref, person.entry_type) == ("900001", "individual")
    assert person.primary_name == "ZORAN KAPLANOVIC VESTRA"
    assert person.names == ["ZORAN KAPLANOVIC VESTRA", "Zoran Kaplan"]  # empty alias skipped
    assert person.listed_on == date(2015, 7, 1)  # zoned date
    assert person.reference == "TSi.001" and person.dates_of_birth == ["1970"]
    assert (firm.entry_type, firm.names) == (
        "entity",
        ["NORTHWIND QUARRY TRADING COMPANY", "Northwind Quarry"],
    )


def test_uk_csv_groups_rows_and_skips_ships() -> None:
    parsed = parse_uk_csv(UK_CSV)
    assert parsed.source == "uk_sanctions_list" and parsed.generated_on == date(2026, 12, 16)
    assert [e.external_ref for e in parsed.entries] == ["TST0001", "TST0002"]
    person = parsed.entries[0]
    assert person.primary_name == "Odessa Marit QUILLBRANDT"  # Name 1..5, then Name 6
    assert person.names == ["Odessa Marit QUILLBRANDT", "Dessa QUILLBRANDT"]
    assert person.listed_on == date(2020, 3, 2) and person.nationalities == ["Testland"]
    assert parsed.skipped == []


@pytest.mark.parametrize(
    ("parser", "raw", "fragment"),
    [
        (parse_un_xml, b"<OTHER_LIST/>", "CONSOLIDATED_LIST"),
        (parse_un_xml, b"not xml", "not valid XML"),
        (parse_un_xml, BILLION_LAUGHS, "not valid XML"),
        (parse_un_xml, UN_XML.replace(b"2026-12-18T00:00:03.414Z", b"soon"), "dateGenerated"),
        (parse_uk_csv, UK_CSV.replace(b"Report Date", b"Generated"), "Report Date"),
        (parse_uk_csv, UK_CSV.replace(b"Designation Type", b"Kind"), "no column"),
        (parse_uk_csv, b"\xff\xfe\x00", "UTF-8"),
    ],
    ids=[
        "wrong-root",
        "not-xml",
        "entity-expansion",
        "no-date",
        "no-report-date",
        "column",
        "utf8",
    ],
)
def test_bad_files_are_refused(parser: Any, raw: bytes, fragment: str) -> None:
    with pytest.raises(SanctionsFileError) as err:
        parser(raw)
    assert fragment in str(err.value)


# ----------------------------------------------------------------------------- pack
def _raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (rule_packs_dir() / "kyc" / "sanctions" / "v1" / "pack.json").read_bytes()
    )
    return data


def test_pack_v1(pack: ScreeningPack) -> None:
    assert pack.status == "draft" and len(pack.sha256) == 64
    assert [s.code for s in pack.sources] == ["un_consolidated", "uk_sanctions_list"]
    assert pack.match_threshold == Decimal("0.85")
    assert any("pk_nacta" in g for g in pack.gaps)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["sources"].append(dict(d["sources"][0])),
        lambda d: d["sources"][0].update(url="http://example.test"),
        lambda d: d.update(match_threshold="0.4"),
        lambda d: d["ignore_tokens"].append("Ltd."),
        lambda d: d.update(unknown=1),
    ],
    ids=["duplicate-source", "not-https", "threshold-too-low", "bad-ignore-token", "unknown-key"],
)
def test_a_broken_screening_pack_is_refused(mutate: Any) -> None:
    data = _raw()
    mutate(data)
    with pytest.raises(ScreeningPackError):
        parse_screening_pack(json.dumps(data).encode())


# ----------------------------------------------------------------------------- matching
def test_normalise(pack: ScreeningPack) -> None:
    ignore = frozenset(pack.ignore_tokens)
    assert normalise("  Dr. José  O'Neil-Smith ", ignore) == ["jose", "o", "neil", "smith"]
    assert normalise("Ravi Textiles (Pvt.) Ltd", ignore) == ["ravi", "textiles"]
    assert normalise("ALI ali Ali", ignore) == ["ali"]
    assert normalise("حاجی", ignore) == []


def _s(a: str, b: str, pack: ScreeningPack) -> Decimal:
    ignore = frozenset(pack.ignore_tokens)
    return score(normalise(a, ignore), normalise(b, ignore), pack)


def test_scores(pack: ScreeningPack) -> None:
    assert _s("Zoran Kaplanovic", "KAPLANOVIC, Zoran", pack) == Decimal(1)
    assert _s("Ali Khan", "Ali Raza Khan", pack) == Decimal(1)  # every word found
    assert _s("Zoran Kaplanovich", "Zoran Kaplanovic", pack) >= pack.match_threshold
    assert _s("Amna Siddiqui", "Zoran Kaplanovic", pack) < pack.match_threshold
    assert _s("Khan", "Ali Raza Khan", pack) < pack.match_threshold  # one word is not enough
    assert _s("", "Zoran", pack) == Decimal(0)


def test_best_candidates_one_per_entry_best_first(pack: ScreeningPack) -> None:
    ignore = frozenset(pack.ignore_tokens)

    def row(entry: str, name: str) -> dict[str, Any]:
        return {
            "entry_id": entry,
            "source": "un_consolidated",
            "external_ref": entry,
            "entry_type": "individual",
            "name": name,
            "primary_name": name,
            "reference": None,
            "regime": None,
            "tokens": normalise(name, ignore),
        }

    rows = [
        row("A", "Zoran Kaplanovic"),
        row("A", "Zoran Kaplan"),
        row("B", "Zoran Kaplanovich Vestra"),
        row("C", "Unrelated Person"),
    ]
    found = best_candidates(normalise("Zoran Kaplanovic", ignore), rows, pack)
    assert [c.entry_id for c in found] == ["A", "B"]
    assert found[0].matched_name == "Zoran Kaplanovic" and found[0].score == Decimal(1)


words = st.lists(
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=8),
    min_size=1,
    max_size=4,
    unique=True,
)


@given(a=words, b=words, data=st.data())
def test_score_properties(a: list[str], b: list[str], data: st.DataObject) -> None:
    pack = load_screening_pack("v1")
    s = score(a, b, pack)
    assert Decimal(0) <= s <= Decimal(1)
    assert score(a, a, pack) == Decimal(1)
    shuffled = data.draw(st.permutations(a))
    assert score(list(shuffled), b, pack) == s  # word order never matters


# ----------------------------------------------------------------------------- basis
@pytest.mark.asyncio
async def test_basis_needs_san01_naming_the_pack_and_sources(
    pack: ScreeningPack, monkeypatch: pytest.MonkeyPatch
) -> None:
    content: dict[str, Any] | None = {
        "screening_pack": pack.reference,
        "sources": ["uk_sanctions_list", "un_consolidated"],
    }

    async def fake_active(_s: object, code: str) -> ActivePolicy | None:
        if content is None:
            return None
        return ActivePolicy(code=code, version=2, content=content, effective_from=date(2027, 1, 1))

    monkeypatch.setattr(router_module, "active_policy", fake_active)
    session: Any = object()
    assert (await router_module.sanctions_production_basis(session, pack))["production_ready"]
    # The draft SAN-01 also lists the NACTA list, which has no import yet: not ready.
    content = {
        "screening_pack": pack.reference,
        "sources": ["un_consolidated", "uk_sanctions_list", "pk_nacta"],
    }
    assert not (await router_module.sanctions_production_basis(session, pack))["production_ready"]
    content = None
    assert not (await router_module.sanctions_production_basis(session, pack))["production_ready"]
