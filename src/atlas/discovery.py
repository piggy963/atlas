"""Directory parsers. Neither faculty titles nor directory rows prove lab leadership."""

import re
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from pydantic import Field

from atlas.config import Source, StrictModel
from atlas.mapping import clean_name, extract_mapping

PARSER_VERSION = "directory-v3"


class LeaderReference(StrictModel):
    name: str = ""
    url: str | None = None
    source_key: str | None = None


def canonical_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path or "/",
            urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True))),
            "",
        )
    )


class Candidate(StrictModel):
    kind: Literal["lab", "researcher"]
    source_key: str
    name: str
    url: str | None = None
    fields: dict[str, str | list[str]] = Field(default_factory=dict)
    excerpt: str
    leaders: list[LeaderReference] = Field(default_factory=list)
    identity_url: str | None = None


class ParsedPage(StrictModel):
    candidates: list[Candidate] = Field(default_factory=list)
    rows_seen: int = 0
    rejected_rows: int = 0
    next_url: str | None = None
    accepted_rows: int = 0
    excluded_rows: int = 0
    issues: list[dict] = Field(default_factory=list)


def parse_records(soup, source, page_url):
    result = ParsedPage()
    for number, row in enumerate(soup.select(source.row_selector), 1):
        if row.name == "tr" and not row.select("td"):
            continue
        result.rows_seen += 1
        if source.excluded_row_selector:
            import soupsieve

            if soupsieve.match(source.excluded_row_selector, row):
                result.excluded_rows += 1
                continue
        emitted = []
        for record in source.records:
            fields = {
                key: extract_mapping(row, mapping, page_url)
                for key, mapping in record.fields.items()
            }
            missing = [
                key
                for key, mapping in record.fields.items()
                if mapping.required and not fields[key]
            ]
            name = fields.get(record.label_field, "")
            if missing or not isinstance(name, str) or not name:
                result.issues.append(
                    {
                        "row": number,
                        "kind": record.kind,
                        "missing_fields": missing or [record.label_field],
                    }
                )
                continue
            if record.kind == "researcher":
                name = clean_name(name)
                fields["researcher_name"] = name
            url = fields.get(record.url_field) if record.url_field else None
            key = fields.get(record.key_field) if record.key_field else url
            key = str(key or name.casefold())
            candidate = Candidate(
                kind=record.kind,
                source_key=record.kind + ":" + canonical_url(key)
                if urlsplit(key).scheme in ("http", "https")
                else record.kind + ":" + key,
                name=name,
                url=url or None,
                fields=fields,
                excerpt=row.get_text(" ", strip=True)[:4000],
                identity_url=fields.get(record.identity_url_field) or None,
            )
            emitted.append(candidate)
        people = [candidate for candidate in emitted if candidate.kind == "researcher"]
        for candidate in emitted:
            if candidate.kind != "lab":
                continue
            names = candidate.fields.get("leader_names", candidate.fields.get("listed_leader", []))
            names = [names] if isinstance(names, str) and names else names
            urls = candidate.fields.get("leader_urls", [])
            urls = [urls] if isinstance(urls, str) and urls else urls
            for index, name in enumerate(names):
                candidate.leaders.append(
                    LeaderReference(
                        name=clean_name(name), url=urls[index] if index < len(urls) else None
                    )
                )
            if source.effective_authority == "group_leaders":
                candidate.leaders.extend(
                    LeaderReference(
                        name=p.name, url=p.identity_url or p.url, source_key=p.source_key
                    )
                    for p in people
                )
        result.candidates.extend(emitted)
        if emitted:
            result.accepted_rows += 1
        else:
            result.rejected_rows += 1
    return result


def parse_directory(html: str, source: Source, page_url: str) -> ParsedPage:
    soup = BeautifulSoup(html, "html.parser")
    if source.parser == "html_records":
        result = parse_records(soup, source, page_url)
        next_node = soup.select_one(source.next_selector) if source.next_selector else None
        if next_node and next_node.get("href"):
            result.next_url = urljoin(page_url, str(next_node["href"]))
        return result
    result = ParsedPage()
    for row in soup.select(source.row_selector):
        # Table headings are not unparsed lab rows.
        if source.parser == "lab_table" and not row.select("td"):
            continue
        name_node = row.select_one(source.name_selector)
        name = name_node.get_text(" ", strip=True) if name_node else ""
        # Some institutional directories use td instead of th for headings.
        if name.casefold() in {label.casefold() for label in source.header_labels}:
            continue
        result.rows_seen += 1
        if not name:
            result.rejected_rows += 1
            continue
        if source.parser == "people_cards":
            name = re.sub(r"^(professor|prof\.?|dr\.?)\s+", "", name, flags=re.I)
        link = row.select_one(source.link_selector) if source.link_selector else row
        href = link.get("href") if link else None
        url = urljoin(page_url, str(href)) if href else None
        if url and urlsplit(url).scheme not in ("https", "http"):
            url = None
        fields = {"name": name}
        if source.parser == "lab_table":
            fields["research_title"] = name
        if url:
            fields["url"] = url
        for key, selector in (
            ("listed_leader", source.leader_selector),
            ("listed_role", source.role_selector),
        ):
            node = row.select_one(selector) if selector else None
            if node:
                fields[key] = node.get_text(" ", strip=True)
        # Names are a fallback source-local key only, never a canonical entity ID.
        key = "url:" + canonical_url(url) if url else "name:" + name.casefold()
        result.candidates.append(
            Candidate(
                kind="lab" if source.kind == "labs" else "researcher",
                source_key=key,
                name=name,
                url=url,
                fields=fields,
                leaders=[LeaderReference(name=fields["listed_leader"])]
                if fields.get("listed_leader")
                else [],
                identity_url=url
                if url and urlsplit(url).hostname in source.allowed_hosts
                else None,
                excerpt=row.get_text(" ", strip=True)[:4000],
            )
        )
        result.accepted_rows += 1
    next_node = soup.select_one(source.next_selector) if source.next_selector else None
    if next_node and next_node.get("href"):
        result.next_url = urljoin(page_url, str(next_node["href"]))
    return result
