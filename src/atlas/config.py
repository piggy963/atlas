"""Validated TOML source registry; configurations contain no executable code."""

import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import soupsieve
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


class FieldMapping(StrictModel):
    selector: str = ":scope"
    attribute: str | None = None
    multiple: bool = False
    required: bool = False
    value: str | None = None


class RecordMapping(StrictModel):
    kind: Literal["lab", "researcher"]
    label_field: str
    url_field: str | None = None
    key_field: str | None = None
    identity_url_field: str | None = None
    fields: dict[str, FieldMapping]


class ProfileConfig(StrictModel):
    role: Literal["institutional_group", "researcher", "lab_website"] = "institutional_group"
    content_selector: str | None = None
    research_selector: str | None = None
    identity_selector: str = "h1"
    field_mappings: dict[str, FieldMapping] = Field(default_factory=dict)
    lab_link_selector: str | None = None
    research_labels: list[str] = Field(default_factory=list)
    stop_labels: list[str] = Field(default_factory=list)
    exclude_paths: list[str] = Field(default_factory=list)
    lab_site_hosts: list[str] = Field(default_factory=list)
    exclude_text_patterns: list[str] = Field(default_factory=list)
    review_patterns: list[str] = Field(default_factory=list)


class CrawlConfig(StrictModel):
    max_pages: int = Field(default=6, ge=1, le=30)
    max_depth: int = Field(default=2, ge=0, le=5)
    max_paragraphs: int = Field(default=3, ge=1, le=20)
    source_chars: int = Field(default=6000, ge=100, le=50000)
    aggregate_chars: int = Field(default=20000, ge=100, le=100000)


class Source(StrictModel):
    id: str
    organization_id: str
    kind: Literal["labs", "pis"]
    url: str
    parser: Literal["lab_table", "people_cards", "html_records"]
    authority: Literal["lab_directory", "group_leaders", "people", "affiliates"] | None = None
    records: list[RecordMapping] = Field(default_factory=list)
    profile: ProfileConfig = Field(default_factory=ProfileConfig)
    crawl: CrawlConfig = Field(default_factory=CrawlConfig)
    pages: list[str] = Field(default_factory=list)
    allowed_paths: list[str] = Field(default_factory=lambda: ["/"])
    enabled: bool = False
    access_reviewed: bool = False
    access_notes: str
    allowed_hosts: list[str]
    row_selector: str
    excluded_row_selector: str | None = None
    name_selector: str = ""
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
        if self.parser != "html_records" and (self.kind == "labs") != (self.parser == "lab_table"):
            raise ValueError("parser and source kind disagree")
        if self.parser == "html_records":
            if not self.records or self.authority is None:
                raise ValueError("Explicit HTML records require mappings and source authority")
            for record in self.records:
                for key in (
                    record.label_field,
                    record.url_field,
                    record.key_field,
                    record.identity_url_field,
                ):
                    if key and key not in record.fields:
                        raise ValueError(f"Missing mapping for {key}")
                    if key and record.fields[key].multiple:
                        raise ValueError("Identity, label and URL fields must be scalar mappings")
                if record.kind == "lab" and self.authority not in (
                    "lab_directory",
                    "group_leaders",
                ):
                    raise ValueError("Only authoritative lab/group-leader sources may emit labs")
        selectors = [
            self.excluded_row_selector,
            self.row_selector,
            self.name_selector,
            self.link_selector,
            self.leader_selector,
            self.role_selector,
            self.next_selector,
            self.profile.content_selector,
            self.profile.research_selector,
            self.profile.identity_selector,
            self.profile.lab_link_selector,
        ]
        selectors += [field.selector for record in self.records for field in record.fields.values()]
        selectors += [field.selector for field in self.profile.field_mappings.values()]
        for selector in filter(None, selectors):
            try:
                soupsieve.compile(selector)
            except soupsieve.SelectorSyntaxError as error:
                raise ValueError(f"Invalid selector: {error}") from error
        import re

        for pattern in [*self.profile.exclude_text_patterns, *self.profile.review_patterns]:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError(f"Invalid text pattern: {error}") from error
        for url in [self.url, *self.pages]:
            parts = urlsplit(url)
            if parts.scheme not in ("https", "http") or parts.hostname not in self.allowed_hosts:
                raise ValueError("Directory page outside reviewed hosts")
            if not any((parts.path or "/").startswith(prefix) for prefix in self.allowed_paths):
                raise ValueError("Directory page outside reviewed paths")
        return self

    @property
    def effective_authority(self):
        return self.authority or ("lab_directory" if self.parser == "lab_table" else "people")


class Registry(StrictModel):
    version: Literal[1, 2] = 1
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
    def read(file, stack):
        file = file.resolve()
        if file in stack:
            raise ValueError("Configuration include cycle")
        with file.open("rb") as stream:
            data = tomllib.load(stream)
        if set(data) - {"version", "include", "organizations", "sources"}:
            raise ValueError(f"Unknown registry keys in {file}")
        if data.get("version", 1) not in (1, 2):
            raise ValueError(f"Unsupported registry version in {file}")
        included = data.pop("include", [])
        if not isinstance(included, list) or not all(isinstance(name, str) for name in included):
            raise ValueError("Configuration include must be a list of filenames")
        for name in included:
            child = read(file.parent / name, stack | {file})
            data.setdefault("organizations", []).extend(child.get("organizations", []))
            data.setdefault("sources", []).extend(child.get("sources", []))
        return data

    try:
        return Registry.model_validate(read(path, set()))
    except soupsieve.SelectorSyntaxError as error:
        raise ValueError(f"Invalid selector: {error}") from error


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
