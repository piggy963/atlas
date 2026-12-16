"""Declarative text/attribute mappings shared by listings and profiles."""

import re
from urllib.parse import urljoin, urlsplit


def extract_mapping(root, mapping, base_url):
    if mapping.value is not None:
        return [mapping.value] if mapping.multiple else mapping.value
    nodes = [root] if mapping.selector == ":scope" else root.select(mapping.selector)
    values = []
    for node in nodes:
        value = (
            node.get(mapping.attribute, "") if mapping.attribute else node.get_text(" ", strip=True)
        )
        if isinstance(value, list):
            value = " ".join(value)
        value = " ".join(str(value).split())
        if mapping.attribute == "href" and value:
            value = urljoin(base_url, value)
            if urlsplit(value).scheme not in ("http", "https"):
                value = ""
        if value and value not in values:
            values.append(value)
    return values if mapping.multiple else (values[0] if values else "")


def clean_name(name):
    return re.sub(r"^(professor|prof\.?|dr\.?)\s+", "", name, flags=re.I).strip()
