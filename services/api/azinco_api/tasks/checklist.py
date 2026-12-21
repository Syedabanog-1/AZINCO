"""Completeness checklist per service (Base Standard §9.5; ADR-0026).

`rule-packs/tasks/checklist/<version>/pack.json` lists the source records each service needs. A
task's checklist is the union over its services: an item is required if any of them requires it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from azinco_api.engagement.letter import SERVICES
from azinco_api.onboarding.coa import rule_packs_dir


class ChecklistPackError(ValueError):
    """The checklist pack is missing or invalid."""


class _Item(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(pattern=r"^[a-z][a-z0-9_]{2,40}$")
    title: str = Field(min_length=3, max_length=200)
    hint: str = Field(max_length=300)
    services: dict[str, Literal["required", "optional"]] = Field(min_length=1)


class ChecklistPack(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pack_id: str
    version: str = Field(pattern=r"^v[1-9][0-9]{0,2}$")
    status: Literal["draft", "approved"]
    prepared_on: str
    source: str
    approvals_required: list[str]
    note: str
    items: list[_Item] = Field(min_length=1)
    sha256: str = ""

    @model_validator(mode="after")
    def _valid(self) -> ChecklistPack:
        codes = [i.code for i in self.items]
        if len(set(codes)) != len(codes):
            raise ValueError("item codes must be unique")
        for item in self.items:
            unknown = set(item.services) - set(SERVICES)
            if unknown:
                raise ValueError(f"{item.code}: unknown services {sorted(unknown)}")
        covered = {s for i in self.items for s in i.services}
        if covered != set(SERVICES):
            raise ValueError(f"services without any item: {sorted(set(SERVICES) - covered)}")
        return self

    @property
    def reference(self) -> dict[str, str]:
        return {"id": self.pack_id, "version": self.version, "sha256": self.sha256}


@dataclass(frozen=True)
class ChecklistLine:
    code: str
    title: str
    hint: str
    required: bool
    services: tuple[str, ...]


def parse_pack(raw: bytes) -> ChecklistPack:
    try:
        data: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ChecklistPackError(f"checklist pack is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ChecklistPackError("checklist pack must be a JSON object")
    data["sha256"] = hashlib.sha256(raw).hexdigest()
    try:
        return ChecklistPack.model_validate(data)
    except ValueError as exc:
        raise ChecklistPackError(str(exc)) from exc


@lru_cache(maxsize=4)
def load_pack(version: str = "v1") -> ChecklistPack:
    path = rule_packs_dir() / "tasks" / "checklist" / version / "pack.json"
    if not path.is_file():
        raise ChecklistPackError(f"task checklist pack {version} not found")
    return parse_pack(path.read_bytes())


def lines_for(pack: ChecklistPack, services: Sequence[str]) -> list[ChecklistLine]:
    """The checklist for these services, in pack order; required if any service requires it."""
    chosen = set(services)
    out: list[ChecklistLine] = []
    for item in pack.items:
        used = tuple(s for s in SERVICES if s in chosen and s in item.services)
        if not used:
            continue
        required = any(item.services[s] == "required" for s in used)
        out.append(ChecklistLine(item.code, item.title, item.hint, required, used))
    return out
