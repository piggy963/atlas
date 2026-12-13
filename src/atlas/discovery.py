"""Directory parsers. Neither faculty titles nor directory rows prove lab leadership."""

import re
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from pydantic import Field

from atlas.config import Source, StrictModel

PARSER_VERSION = "directory-v2"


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
    fields: dict[str, str] = Field(default_factory=dict)
    excerpt: str


class ParsedPage(StrictModel):
    candidates: list[Candidate] = Field(default_factory=list)
    rows_seen: int = 0
    rejected_rows: int = 0
    next_url: str | None = None


def parse_directory(html: str, source: Source, page_url: str) -> ParsedPage:
    soup = BeautifulSoup(html, "html.parser")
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
                excerpt=row.get_text(" ", strip=True)[:4000],
            )
        )
    next_node = soup.select_one(source.next_selector) if source.next_selector else None
    if next_node and next_node.get("href"):
        result.next_url = urljoin(page_url, str(next_node["href"]))
    return result
