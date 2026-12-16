"""Local, source-preserving research passage and relevant-link extraction."""

import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, NavigableString, Tag

RESEARCH = re.compile(r"^(?:our\s+)?research(?:\s+(?:interests?|summary|overview))?$", re.I)
STOP = re.compile(
    r"^(?:contact(?:\s+details)?|join(?:\s+us)?|recruitment|vacancies|positions|"
    r"(?:selected\s+)?publications|(?:group\s+)?members|(?:our\s+)?team|"
    r"(?:related\s+)?links|group\s+website|lab\s+website|acknowledg\w*|funding|"
    r"biography|education|career|news|references|cookies?|privacy|"
    r"(?:(?:current|recent|more distant)\s+)?lab\s+members|"
    r"we\s+welcome|w\s+e\s+welcome)(?:\s|$)",
    re.I,
)
SIGNAL = re.compile(
    r"\b(?:our\s+(?:lab(?:oratory)?|group|research|work)|"
    r"we\s+(?:study|investigate|explore|aim|seek|develop|use|focus)|"
    r"research\s+(?:aims|focuses|interests)|the\s+(?:lab|group)\s+(?:studies|focuses))\b",
    re.I,
)
GROUP_INTRO = re.compile(
    r"\bwe are (?:an? )?(?:\w+\s+){0,3}(?:research group|laboratory|lab)\b", re.I
)
POINTER = re.compile(r"^(?:please )?(?:visit|see|click|read|find)\b", re.I)
SOCIAL = (
    "facebook.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "instagram.com",
    "youtube.com",
    "youtu.be",
    "bsky.app",
    "tiktok.com",
    "researchgate.net",
    "scholar.google.com",
    "pubmed.ncbi.nlm.nih.gov",
    "doi.org",
    "orcid.org",
    "github.com",
    "biorxiv.org",
    "nature.com",
    "science.org",
)


def normalized(text):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def label(text):
    return re.sub(r"[\s:：.!?–—-]+$", "", " ".join(text.split())).strip()


def principal(html, content_selector=None):
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select("script,style,nav,footer,header,aside,form,noscript,[hidden]"):
        if (
            node.name == "header"
            and node.select_one("h1")
            and node.find_parent(["main", "article"])
        ):
            continue
        node.decompose()
    return (
        (soup.select_one(content_selector) if content_selector else None)
        or soup.select_one("main,[role=main],article,#content,.main-content")
        or soup.body
        or soup
    )


def blocks(root):
    """Yield readable blocks, retaining plain-text labels and nonstandard headings."""
    for node in root.children:
        if isinstance(node, NavigableString):
            text = " ".join(str(node).split())
            if text:
                yield "text", text
        elif isinstance(node, Tag):
            if node.name in ("figure", "figcaption"):
                continue
            text = node.get_text(" ", strip=True)
            if not text:
                continue
            if re.fullmatch(r"h[1-6]", node.name):
                yield "heading", text
            elif node.name == "pre":
                for paragraph in re.split(r"\n\s*\n", node.get_text(" ", strip=False)):
                    paragraph = " ".join(paragraph.split())
                    if paragraph:
                        yield "paragraph", paragraph
            elif node.name in ("p", "ul", "ol", "blockquote"):
                yield "paragraph", text
            elif node.name in ("strong", "b") and len(text) < 100:
                yield "label", text
            elif node.name in ("a", "span", "em", "i"):
                yield "text", text
            else:
                yield from blocks(node)


def clip(text, remaining):
    if len(text) <= remaining:
        return text
    prefix = text[:remaining]
    sentences = list(re.finditer(r"[.!?](?:\s|$)", prefix))
    if sentences:
        return prefix[: sentences[-1].start() + 1].strip()
    return prefix.rsplit(" ", 1)[0].rstrip() if " " in prefix else prefix


def bounded(paragraphs, max_paragraphs=3, max_chars=6000):
    result = []
    for paragraph in paragraphs:
        remaining = max_chars - len("\n\n".join(result)) - (2 if result else 0)
        if remaining <= 0 or len(result) >= max_paragraphs:
            break
        value = clip(paragraph, remaining)
        if value:
            result.append(value)
        if len(value) < len(paragraph):
            break
    return result


def duplicate(text, previous):
    key = normalized(text)
    for other in previous:
        old = normalized(other)
        if key == old or (len(key) > 100 and key in old):
            return True
        if SequenceMatcher(None, key, old, autojunk=False).ratio() >= 0.9:
            return True
    return False


def extract_description(html, *, trusted=False, identities=(), profile=None, crawl=None):
    root = principal(html, profile.content_selector if profile else None)
    sequence = list(blocks(root))
    page_text = normalized(root.get_text(" ", strip=True))
    identified = trusted or any(
        normalized(identity) in page_text
        for identity in identities
        if len(normalized(identity)) > 4
    )
    if not identified:
        return [], "none"

    def limit(values):
        if profile:
            values = [
                v for v in values if not any(re.search(p, v) for p in profile.exclude_text_patterns)
            ]
        return bounded(
            values, crawl.max_paragraphs if crawl else 3, crawl.source_chars if crawl else 6000
        )

    if profile and profile.research_selector:
        sections = root.select(profile.research_selector)
        selected = []
        for section in sections:
            for kind, text in blocks(section):
                if STOP.match(label(text)) or (
                    profile
                    and label(text).casefold() in {v.casefold() for v in profile.stop_labels}
                ):
                    break
                if kind in ("paragraph", "text") and len(text) >= 15 and not POINTER.match(text):
                    selected.append(text)
        if selected:
            return limit(selected), "explicit"
    paragraphs = []
    active = False
    for kind, text in sequence:
        heading = label(text)
        if RESEARCH.fullmatch(heading) or (
            profile and heading.casefold() in {v.casefold() for v in profile.research_labels}
        ):
            active = True
            continue
        if active and (
            STOP.match(heading)
            or kind == "heading"
            or (profile and heading.casefold() in {v.casefold() for v in profile.stop_labels})
        ):
            active = False
        if (
            active
            and len(text) >= 15
            and not POINTER.match(text)
            and not duplicate(text, paragraphs)
        ):
            paragraphs.append(text)
    if paragraphs:
        return limit(paragraphs), "explicit"
    # Fallback only quotes substantial research prose; no generated scientific claims.
    selected = []
    following = False
    excluded_section = False
    for kind, text in sequence:
        if STOP.match(label(text)):
            excluded_section = True
            following = False
            continue
        if kind == "heading":
            excluded_section = False
            following = False
            continue
        if excluded_section:
            continue
        if len(text) < 80:
            continue
        if re.search(
            r"\b(?:doi:|pmid:|curriculum vitae|cookie policy|apply now|"
            r"applications|vacancies|recruiting|positions available|welcome.*students)\b",
            text,
            re.I,
        ):
            following = False
            continue
        if POINTER.match(text):
            continue
        if SIGNAL.search(text) or GROUP_INTRO.search(text) or (following and kind == "paragraph"):
            selected.append(text)
            following = True
    return limit(selected), "fallback" if selected else "none"


def url_key(url):
    p = urlsplit(url)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query, ""))


def relevant_links(html, base, *, identities=(), role="institutional_group", profile=None):
    """Stable priority: explicit group website, research/projects, then about."""
    institutional = role != "lab_website"
    root = principal(html) if institutional else BeautifulSoup(html, "html.parser")
    for node in root.select("footer,aside,script,style"):
        node.decompose()
    links = {}
    for a in root.select("a[href]"):
        url = url_key(urljoin(base, a["href"]))
        p = urlsplit(url)
        host = p.hostname or ""
        if p.scheme not in ("http", "https") or not host:
            continue
        if any(host == domain or host.endswith("." + domain) for domain in SOCIAL):
            continue
        if re.search(r"\.(?:pdf|docx?|pptx?|zip|jpg|png|svg|bib|csv|xml)$", p.path, re.I):
            continue
        text = normalized(a.get_text(" ", strip=True))
        hint = text + " " + normalized(p.path)
        if re.search(
            r"\b(?:login|signin|share|privacy|cookie|publication|publications|news|events|"
            r"contact|vacancies|postgraduate|undergraduate|facilities|training|"
            r"admissions|courses|teaching|briefings|open research|posts?|blogs?)\b",
            hint,
        ):
            continue
        explicit = bool(re.search(r"\b(?:lab|laboratory|group) (?:web\s*site|homepage)\b", text))
        named = any(normalized(v) in text for v in identities if len(normalized(v)) > 4)
        same_host = host == urlsplit(base).hostname
        if profile and any(p.path.startswith(prefix) for prefix in profile.exclude_paths):
            continue
        selected_link = bool(
            profile and profile.lab_link_selector and a in root.select(profile.lab_link_selector)
        )
        if selected_link:
            explicit = True
        if explicit or named:
            priority = 0
        elif (
            same_host
            and not institutional
            and (
                re.fullmatch(r"(?:our )?(?:research|projects?)(?: areas| overview)?", text)
                or re.search(r"/(?:research|projects?)(?:/|\.|$)", p.path, re.I)
            )
        ):
            priority = 1
        elif (
            same_host
            and not institutional
            and (
                re.fullmatch(r"about(?: us| the lab| the group)?|overview", text)
                or re.search(r"/(?:about|overview)(?:/|\.|-|$)", p.path, re.I)
            )
        ):
            priority = 2
        else:
            continue
        # A department-wide /research page does not describe a specific lab.
        if institutional and p.path.rstrip("/") in (
            "/research",
            "/about",
            "/about-us",
        ):
            continue
        if url != url_key(base):
            proposal = (priority, url, explicit or named)
            if url not in links or proposal[0] < links[url][0]:
                links[url] = proposal
    return sorted(links.values())
