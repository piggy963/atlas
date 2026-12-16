"""Read-only reference comparisons, independent of any institution or workbook."""

import re
import unicodedata
from urllib.parse import urlsplit


def text_key(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("&", " and ")
    return " ".join(re.findall(r"\w+", text))


def name_key(value):
    return "".join(text_key(value).split())


def url_key(value):
    parsed = urlsplit(str(value or "").strip())
    return ((parsed.hostname or "").removeprefix("www.").lower(), parsed.path.rstrip("/") or "/")


def compare_fields(expected, actual, *, contains=()):
    results = {}
    for key, value in expected.items():
        observed = actual.get(key)
        if not value:
            continue
        if not observed:
            result = "missing"
        elif key in contains:
            result = "match" if text_key(value) in text_key(observed) else "different"
        elif key.endswith("url") or key in ("website", "official_profile"):
            result = "match" if url_key(value) == url_key(observed) else "different"
        else:
            result = "match" if text_key(value) == text_key(observed) else "different"
        results[key] = {"expected": value, "actual": observed, "status": result}
    return results


def evaluate_reference(connection, reference):
    """Reference: organization_id, labs/researchers [{name,url,fields,contains}]."""
    from atlas.scope import organization_ids, scoped_entities

    units = organization_ids(connection, reference["organization_id"])
    ids = scoped_entities(connection, units)
    results = []
    for kind, table, url_column in [
        ("lab", "labs", "website"),
        ("researcher", "researchers", "official_profile"),
    ]:
        records = [dict(r) for r in connection.execute(f"SELECT * FROM {table}") if r["id"] in ids]
        for expected in reference.get(table, []):
            matches = []
            if expected.get("url"):
                matches = [
                    r
                    for r in records
                    if r[url_column] and url_key(r[url_column]) == url_key(expected["url"])
                ]
            if not matches:
                matches = [r for r in records if name_key(r["name"]) == name_key(expected["name"])]
            entity = matches[0] if len(matches) == 1 else None
            results.append(
                {
                    "kind": kind,
                    "reference_name": expected["name"],
                    "matches": len(matches),
                    "entity_id": entity["id"] if entity else None,
                    "fields": compare_fields(
                        expected.get("fields", {}),
                        entity or {},
                        contains=expected.get("contains", []),
                    ),
                }
            )
    return {
        "organization_id": reference["organization_id"],
        "records": results,
        "pass": all(
            r["matches"] == 1 and all(f["status"] == "match" for f in r["fields"].values())
            for r in results
        ),
    }
