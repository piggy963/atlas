"""Deterministic identifier and abstract extraction without generated text."""

import json
import re
import unicodedata
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup


def normalized(value):
    return "".join(c for c in unicodedata.normalize("NFKD", value or "").casefold() if c.isalnum())


def doi(value):
    match = re.search(r'10\.\d{4,9}/[^\s<>"\]]+', unquote(value or ""), re.I)
    return match[0].rstrip(".,;:)").lower() if match else None


def author_id(value):
    match = re.fullmatch(
        r"(?:https?://(?:api\.)?openalex\.org/(?:authors/)?)?(A\d+)", value or "", re.I
    )
    return match[1].upper() if match else None


def orcids(value, *, compact=True):
    """Recognise decoded URL/text identifiers, retaining ISO 7064 checksum validation."""
    value = str(value or "")
    for _ in range(2):
        value = unquote(value)
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"[\u2010-\u2015\u2212]", "-", value)
    separator = r"(?:[-\s]?)"
    pattern = (
        r"(?<![\dA-Za-z])(\d{4}"
        + separator
        + r"\d{4}"
        + separator
        + r"\d{4}"
        + separator
        + r"\d{3}[\dXx])(?![\dA-Za-z])"
    )
    result = set()
    for match in re.finditer(pattern, value):
        candidate = match[1]
        if not compact and not re.search(r"[-\s]", candidate):
            continue
        raw = re.sub(r"[-\s]", "", candidate).upper()
        total = 0
        for digit in raw[:15]:
            total = (total + int(digit)) * 2
        check = (12 - total % 11) % 11
        if raw[-1] == ("X" if check == 10 else str(check)):
            result.add("-".join(raw[i : i + 4] for i in range(0, 16, 4)))
    return result


def orcid(value):
    found = orcids(value)
    return next(iter(found)) if len(found) == 1 else None


def identifiers(html, url, *, names=()):
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one("main,article") or soup.body or soup
    dois = {d for a in content.select("a[href]") if (d := doi(a["href"]))}
    # Publication-list bylines may identify other people, not the profile owner.
    for node in content.select(
        'nav,footer,.publications,#publications,[class*="publication-list"]'
    ):
        node.decompose()
    authors, found_orcids, links = set(), set(), []
    excluded = (
        "facebook.com",
        "twitter.com",
        "x.com",
        "linkedin.com",
        "instagram.com",
        "youtube.com",
        "bsky.app",
        "scholar.google.com",
        "researchgate.net",
        "orcid.org",
        "doi.org",
        "europepmc.org",
        "pubmed.ncbi.nlm.nih.gov",
    )
    for a in content.select("a[href]"):
        href = urljoin(url, a["href"])
        aid = author_id(href.rstrip("/"))
        if aid:
            authors.add(aid)
        decoded = unquote(unquote(href))
        # Hyphenated checksum-valid ORCIDs are identifiable even in third-party URLs.
        labelled = bool(re.search(r"orcid|authorid", decoded + " " + a.get_text(" "), re.I))
        found_orcids.update(orcids(decoded, compact=labelled))
        label = " ".join(a.stripped_strings).lower()
        heading = next(
            (
                node
                for node in a.find_all_previous(
                    ["h1", "h2", "h3", "h4", "h5", "h6", "p", "strong", "dt"], limit=8
                )
                if a not in node.descendants and len(node.get_text(" ", strip=True)) <= 80
            ),
            None,
        )
        group_section = bool(
            heading
            and re.search(
                r"(?:research\s+group|personal|lab(?:oratory)?)\s+(?:links?|websites?)",
                heading.get_text(" ", strip=True),
                re.I,
            )
        )
        if (
            re.search(
                r"(?:personal|lab|group|research).*(?:site|page)|(?:personal|lab|group) website"
                r"|(?:lab|group|laboratory|website)(?:\s*\(opens.*)?$",
                label,
            )
            or group_section
            or re.search(r"/(?:research-)?(?:groups?|labs?)(?:/|[-_])|/~[^/]*lab", href, re.I)
        ):
            parsed = urlsplit(href)
            host = parsed.hostname or ""
            if (
                parsed.scheme in ("http", "https")
                and not any(host == domain or host.endswith("." + domain) for domain in excluded)
                and not re.search(r"\.(?:pdf|docx?|pptx?|xlsx?|zip|png|jpe?g)$", parsed.path, re.I)
            ):
                links.append(href)
    text = content.get_text(" ", strip=True)
    for match in re.finditer(r"ORCID(?:\s+iD)?\s*[:：]?\s*(.{0,150})", text, re.I):
        found_orcids.update(orcids(match[1]))
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (ValueError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop()
            if not isinstance(obj, dict):
                continue
            stack.extend(obj.get("@graph") or [])
            kind = obj.get("@type") or []
            if "Person" not in ([kind] if isinstance(kind, str) else kind):
                continue
            if (
                names
                and obj.get("name")
                and normalized(obj["name"]) not in {normalized(n) for n in names}
            ):
                continue
            for field in ("sameAs", "identifier"):
                values = obj.get(field) or []
                values = values if isinstance(values, list) else [values]
                for value in values:
                    raw = json.dumps(value) if isinstance(value, dict) else str(value)
                    if "orcid" in raw.lower():
                        found_orcids.update(orcids(raw))
    return {
        "authors": sorted(authors),
        "orcids": sorted(found_orcids),
        "dois": sorted(dois),
        "links": list(dict.fromkeys(links)),
        "text": text,
    }


def clean_abstract(text):
    soup = BeautifulSoup(text or "", "html.parser")
    for node in soup.select("script,style,nav,footer"):
        node.decompose()
    for node in soup.find_all(["p", "div", "section", "h2", "h3", "h4"]):
        node.insert_before("\n")
        node.insert_after("\n")
    text = "\n".join(
        " ".join(line.split())
        for line in soup.get_text(" ", strip=False).splitlines()
        if line.strip()
    )
    text = re.sub(r"^(?:Abstract|Summary)\s*[:：]?\s*", "", text, flags=re.I).strip()
    words = text.split()
    if len(words) < 25 or len(text) > 30000 or text.endswith(("…", "...")):
        return None
    if re.search(
        "access (?:this|the) article|sign in to (?:read|access)|subscribe to "
        "(?:read|access)|abstract unavailable",
        text,
        re.I,
    ):
        return None
    return text


def inverted_abstract(index):
    if not isinstance(index, dict):
        return None
    positions = {}
    for word, slots in index.items():
        if not isinstance(slots, list):
            return None
        for slot in slots:
            if not isinstance(slot, int) or slot < 0 or slot > 30000 or slot in positions:
                return None
            positions[slot] = word
    if not positions or sorted(positions) != list(range(len(positions))):
        return None
    return clean_abstract(" ".join(positions[i] for i in range(len(positions))))


def html_abstract(html, title, expected_doi=None):
    soup = BeautifulSoup(html, "html.parser")
    metadata = {}
    for tag in soup.select("meta[content]"):
        key = (tag.get("name") or tag.get("property") or "").lower()
        metadata.setdefault(key, []).append(tag["content"])
    page_titles = (
        metadata.get("citation_title", [])
        + metadata.get("dc.title", [])
        + metadata.get("og:title", [])
    )
    page_titles += [h.get_text(" ", strip=True) for h in soup.select("h1")]
    if soup.title:
        page_titles.append(soup.title.get_text(" ", strip=True))
    page_dois = {
        doi(v)
        for key in ("citation_doi", "dc.identifier", "dc.identifier.doi", "prism.doi")
        for v in metadata.get(key, [])
        if doi(v)
    }
    page_dois.update(doi(a["href"]) for a in soup.select("a[href]") if doi(a["href"]))
    matches = (expected_doi and expected_doi in page_dois) or any(
        normalized(t) == normalized(title) for t in page_titles
    )
    # An explicitly different page DOI is a stronger contradiction than a matching title.
    declared = {doi(v) for v in metadata.get("citation_doi", []) if doi(v)}
    if not matches or (expected_doi and declared and expected_doi not in declared):
        return None
    for key in (
        "citation_abstract",
        "dc.description",
        "dcterms.abstract",
        "dc.description.abstract",
    ):
        for text in metadata.get(key, []):
            if result := clean_abstract(text):
                return result, "html_metadata"
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (ValueError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop(0)
            if not isinstance(obj, dict):
                continue
            stack.extend(obj.get("@graph", []))
            kinds = obj.get("@type", [])
            kinds = [kinds] if isinstance(kinds, str) else kinds
            if not any(
                k in ("ScholarlyArticle", "MedicalScholarlyArticle", "Article") for k in kinds
            ):
                continue
            if normalized(obj.get("headline") or obj.get("name")) != normalized(title):
                continue
            if result := clean_abstract(obj.get("abstract") or obj.get("description")):
                return result, "html_jsonld"
    for heading in soup.find_all(re.compile(r"^h[1-6]$")):
        if not re.fullmatch(
            r"(?:Abstract|Summary)\s*[:：]?", heading.get_text(" ", strip=True), re.I
        ):
            continue
        parts = []
        level = int(heading.name[1])
        for node in heading.next_elements:
            if node is heading or node in heading.descendants:
                continue
            name = getattr(node, "name", None)
            if name and re.fullmatch(r"h[1-6]", name) and int(name[1]) <= level:
                break
            if name in ("nav", "footer", "form"):
                break
            if name in ("p", "h3", "h4", "li") and not any(
                getattr(p, "name", None) in ("p", "li")
                for p in node.parents
                if p is not heading.parent
            ):
                parts.append(node.get_text(" ", strip=True))
        if result := clean_abstract("\n".join(parts)):
            return result, "html_section"
    return None
