"""Validated TOML source registry; configurations contain no executable code."""

import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Organization(StrictModel):
    id: str
    name: str
    kind: Literal["university", "institute", "department", "unit", "centre"]
    parent_id: str | None = None
    website: str | None = None
    ror_id: str | None = None


class Source(StrictModel):
    id: str
    organization_id: str
    kind: Literal["labs", "pis"]
    url: str
    parser: Literal["lab_table", "people_cards"]
    enabled: bool = False
    access_reviewed: bool = False
    access_notes: str
    allowed_hosts: list[str]
    row_selector: str
    name_selector: str
    header_labels: list[str] = Field(default_factory=list)
    link_selector: str | None = None
    leader_selector: str | None = None
    role_selector: str | None = None
    next_selector: str | None = None
    max_pages: int = Field(default=10, ge=1, le=100)
    min_records: int = Field(default=1, ge=1)
    request_delay: float = Field(default=3, ge=1)
    cache_hours: float = Field(default=24, ge=0)
    timeout: float = Field(default=25, ge=1, le=120)
    refresh_days: int = Field(default=30, ge=1)

    @model_validator(mode="after")
    def check_source(self):
        parsed = urlsplit(self.url)
        if parsed.scheme != "https" or parsed.hostname not in self.allowed_hosts:
            raise ValueError("source URL must use HTTPS and an allowed host")
        if (self.kind == "labs") != (self.parser == "lab_table"):
            raise ValueError("parser and source kind disagree")
        return self


class Registry(StrictModel):
    version: Literal[1] = 1
    organizations: list[Organization]
    sources: list[Source]

    @model_validator(mode="after")
    def check_references(self):
        ids = {o.id for o in self.organizations}
        if len(ids) != len(self.organizations):
            raise ValueError("duplicate organization IDs")
        if len({s.id for s in self.sources}) != len(self.sources):
            raise ValueError("duplicate source IDs")
        for org in self.organizations:
            if org.parent_id and (org.parent_id not in ids or org.parent_id == org.id):
                raise ValueError(f"invalid parent for {org.id}")
        parents = {o.id: o.parent_id for o in self.organizations}
        for org_id in ids:
            seen = set()
            current = org_id
            while current:
                if current in seen:
                    raise ValueError("organization hierarchy contains a cycle")
                seen.add(current)
                current = parents.get(current)
        for source in self.sources:
            if source.organization_id not in ids:
                raise ValueError(f"unknown organization for {source.id}")
        return self


def load_registry(path: Path) -> Registry:
    with path.open("rb") as stream:
        return Registry.model_validate(tomllib.load(stream))


class Term(StrictModel):
    id: str
    label: str
    facet: Literal[
        "topic", "process", "system", "organism", "experimental_method", "computational_method"
    ]
    aliases: list[str] = Field(default_factory=list)
    ontology_uri: str | None = None
    parent_id: str | None = None


class Vocabulary(StrictModel):
    version: Literal[1] = 1
    terms: list[Term]

    @model_validator(mode="after")
    def check_terms(self):
        ids = {term.id for term in self.terms}
        if len(ids) != len(self.terms):
            raise ValueError("duplicate term IDs")
        for term in self.terms:
            if term.parent_id and term.parent_id not in ids:
                raise ValueError("unknown parent term")
        return self


def load_vocabulary(path: Path) -> Vocabulary:
    with path.open("rb") as stream:
        return Vocabulary.model_validate(tomllib.load(stream))
