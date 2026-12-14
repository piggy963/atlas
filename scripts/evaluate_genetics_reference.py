"""Audit the independent workbook against a read-only database snapshot.

No macros, network requests, migrations or reconciliation are executed. Field
text differences are reported without treating paraphrases as scientific errors.
Run with --strict to return a failure when a definitive benchmark check fails.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import posixpath
import re
import sqlite3
import unicodedata
import zipfile
from collections import Counter
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

S = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
NEGATIVES = (
    "Neha Bhatia",
    "Matt Castle",
    "Jukka Corander",
    "Carol Edwards",
    "Paul Flicek",
    "Ben Hall",
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def text_key(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("&", " and ")
    return " ".join(re.findall(r"\w+", text))


def name_key(value):
    return "".join(text_key(value).split())


def url_key(value):
    parsed = urlsplit(str(value or "").strip())
    return ((parsed.hostname or "").removeprefix("www.").lower(), parsed.path.rstrip("/") or "/")


def urls(value):
    return re.findall(r"https?://[^\s]+", value or "")


def workbook_rows(path):
    """Read OOXML values directly, including the shifted researcher header."""
    with zipfile.ZipFile(path) as archive:
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = [
                "".join(node.itertext())
                for node in ET.fromstring(archive.read("xl/sharedStrings.xml"))
            ]
        targets = {
            r.attrib["Id"]: r.attrib["Target"]
            for r in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        }
        sheets = {}
        for sheet in ET.fromstring(archive.read("xl/workbook.xml")).find("s:sheets", S):
            target = posixpath.normpath(posixpath.join("xl", targets[sheet.attrib[RID]]))
            rows = []
            for row in ET.fromstring(archive.read(target)).findall("s:sheetData/s:row", S):
                cells = {}
                for cell in row.findall("s:c", S):
                    raw = cell.find("s:v", S)
                    value = raw.text if raw is not None else ""
                    if cell.attrib.get("t") == "s":
                        value = strings[int(value)] if value else ""
                    elif cell.attrib.get("t") == "inlineStr":
                        value = "".join(cell.find("s:is", S).itertext())
                    if value:
                        cells[re.sub(r"\d", "", cell.attrib["r"])] = value
                if cells:
                    rows.append({"row": int(row.attrib["r"]), "cells": cells})
            sheets[sheet.attrib["name"]] = rows
    records = {}
    for sheet, id_field, name_field in (
        ("laboratories", "lab_id", "lab_name"),
        ("researchers", "researcher_id", "full_name"),
    ):
        header = None
        items = []
        for row in sheets[sheet]:
            if id_field in row["cells"].values() and name_field in row["cells"].values():
                header = row["cells"]
                continue
            if not header:
                continue
            record = {label: row["cells"].get(column, "") for column, label in header.items()}
            identity = record.get(id_field, "")
            if (sheet == "laboratories" and re.fullmatch(r"\d+", identity)) or (
                sheet == "researchers" and re.fullmatch(r"RES\d+", identity)
            ):
                items.append({"sheet_row": row["row"], **record})
        records[sheet] = items
    return sheets, records


def orcid_valid(value):
    raw = value.replace("-", "")
    if not re.fullmatch(r"\d{15}[\dX]", raw):
        return False
    total = 0
    for digit in raw[:15]:
        total = (total + int(digit)) * 2
    check = (12 - total % 11) % 11
    return raw[-1] == ("X" if check == 10 else str(check))


def evaluate(reference, database, output):
    before = digest(database)
    reference_hash = digest(reference)
    sheets, records = workbook_rows(reference)
    con = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    con.execute("BEGIN")
    labs = [dict(row) for row in con.execute("SELECT * FROM labs")]
    people = [dict(row) for row in con.execute("SELECT * FROM researchers")]
    links = [dict(row) for row in con.execute("SELECT * FROM lab_leadership")]
    candidates = {}
    for row in con.execute(
        "SELECT c.*,m.entity_id FROM candidates c "
        "JOIN source_entity_mappings m ON m.candidate_id=c.id"
    ):
        candidates.setdefault(row["entity_id"], []).append(dict(row))
    profile_aliases = {}
    for row in con.execute(
        "SELECT c.entity_id,f.requested_url,f.final_url FROM fetches f JOIN "
        "(SELECT m.entity_id,c.url FROM source_entity_mappings m "
        "JOIN candidates c ON c.id=m.candidate_id) c "
        "ON c.url=f.requested_url WHERE f.status_code=200"
    ):
        profile_aliases.setdefault(row[0], set()).update(url_key(v) for v in (row[1], row[2]) if v)
    reference_people = records["researchers"]
    # The workbook notes explicitly exclude Bhatia from the core department set.
    exploratory = [r for r in records["laboratories"] if name_key(r["lab_name"]) == "bhatiagroup"]
    reference_labs = [r for r in records["laboratories"] if r not in exploratory]
    notes = {
        "general": sheets["laboratories"][1]["cells"],
        "per_lab": [
            {"row": r["sheet_row"], "name": r["lab_name"], "comment": r["Comments"]}
            for r in records["laboratories"]
            if r.get("Comments")
        ],
    }
    field_rows = []
    lab_matches = []
    person_matches = []

    def field(kind, ref, entity, key, expected, actual, status=None, detail=""):
        if not expected:
            return
        if status is None:
            status = (
                "missing"
                if not actual
                else ("match" if text_key(actual) == text_key(expected) else "different_text")
            )
        field_rows.append(
            {
                "kind": kind,
                "sheet_row": ref["sheet_row"],
                "reference_id": ref.get("lab_id", ref.get("researcher_id")),
                "reference_name": ref.get("lab_name", ref.get("full_name")),
                "entity_id": entity["id"] if entity else "",
                "field": key,
                "status": status,
                "expected": expected,
                "actual": actual or "",
                "detail": detail,
            }
        )

    for ref in reference_people:
        matching = [
            p
            for p in people
            if url_key(p["official_profile"]) == url_key(ref["official_profile_url"])
        ]
        method = "profile_url"
        if not matching:
            matching = [p for p in people if name_key(p["name"]) == name_key(ref["full_name"])]
            method = "unique_normalized_full_name"
        person = matching[0] if len(matching) == 1 else None
        person_matches.append(
            {"reference": ref, "entity": person, "method": method, "matches": len(matching)}
        )
        if person is None:
            continue
        field("researcher", ref, person, "name", ref["full_name"], person["name"])
        field("researcher", ref, person, "position", ref["position"], person["position"])
        field(
            "researcher",
            ref,
            person,
            "official_profile_url",
            ref["official_profile_url"],
            person["official_profile"],
            "match"
            if url_key(ref["official_profile_url"]) == url_key(person["official_profile"])
            else "alternative_url_requires_review",
        )
        for key in ("orcid", "openalex_id"):
            scheme = "openalex" if key == "openalex_id" else "orcid"
            values = [
                r[0]
                for r in con.execute(
                    "SELECT value FROM external_identifiers WHERE entity_id=? AND scheme IN (?,?)",
                    (person["id"], scheme, key),
                )
            ]
            field("researcher", ref, person, key, ref[key], "; ".join(values))

    def lab_urls(lab):
        values = {url_key(lab["website"])} if lab["website"] else set()
        values.update(profile_aliases.get(lab["id"], set()))
        values.update(url_key(c["url"]) for c in candidates.get(lab["id"], []) if c["url"])
        return values

    for ref in reference_labs:
        expected_urls = {
            url_key(u) for key in ("official_url", "external_lab_url") for u in urls(ref[key])
        }
        matching = [lab for lab in labs if expected_urls & lab_urls(lab)]
        method = "group_url_or_recorded_redirect"
        if not matching and "/people/" in ref["official_url"]:
            persons = [
                r
                for r in reference_people
                if url_key(r["official_profile_url"]) == url_key(ref["official_url"])
            ]
            if len(persons) == 1:
                key = name_key(persons[0]["full_name"])
                matching = [
                    lab
                    for lab in labs
                    if any(
                        name_key(json.loads(c["payload_json"])["fields"].get("listed_leader", ""))
                        == key
                        for c in candidates.get(lab["id"], [])
                    )
                ]
                method = "person_profile_and_explicit_directory_leader"
        if not matching:
            path = urlsplit(ref["official_url"]).path
            matching = [
                lab
                for lab in labs
                if any(
                    urlsplit(c["url"] or "").hostname == "live-cambridge-gen-cwp.pantheonsite.io"
                    and urlsplit(c["url"]).path == path
                    for c in candidates.get(lab["id"], [])
                )
            ]
            method = "audit_staging_production_path_correspondence"
        lab = matching[0] if len(matching) == 1 else None
        lab_matches.append(
            {"reference": ref, "entity": lab, "method": method, "matches": len(matching)}
        )
        if lab is None:
            continue
        field("lab", ref, lab, "name", ref["lab_name"], lab["name"])
        for key in ("official_url", "external_lab_url"):
            expected = ref[key]
            if not expected:
                continue
            direct = lab["website"] and url_key(lab["website"]) in {
                url_key(u) for u in urls(expected)
            }
            recorded = lab_urls(lab) & {url_key(u) for u in urls(expected)}
            status = (
                "match"
                if direct
                else "recorded_redirect_alternative"
                if recorded
                else "not_collected"
            )
            field(
                "lab",
                ref,
                lab,
                key,
                expected,
                lab["website"],
                status,
                "Current schema has one website field; official and external URLs "
                "are not separately populated.",
            )
        directory_titles = {
            json.loads(c["payload_json"])["fields"].get("research_title", c["name"])
            for c in candidates.get(lab["id"], [])
            if c["kind"] == "lab"
        }
        title_status = (
            "match"
            if text_key(lab["research_title"]) == text_key(ref["research_title"])
            else (
                "accepted_directory_alternative"
                if lab["research_title"] in directory_titles
                else "different_text"
            )
        )
        field(
            "lab",
            ref,
            lab,
            "research_title",
            ref["research_title"],
            lab["research_title"],
            title_status,
        )
        expected = ref["research_summary"]
        if expected:
            normalized_expected = text_key(expected)
            normalized_actual = text_key(lab["summary"])
            if not lab["summary"]:
                status = "missing"
            elif normalized_expected == normalized_actual:
                status = "match"
            elif normalized_expected == normalized_actual.removeprefix("research interests "):
                status = "content_match_with_heading"
            elif normalized_expected in normalized_actual:
                status = "reference_contained_with_extra_text"
            else:
                status = "text_difference_requires_review"
            similarity = SequenceMatcher(
                None, normalized_expected, normalized_actual, autojunk=False
            ).ratio()
            selected = con.execute(
                "SELECT f.final_url FROM entity_fields ef "
                "JOIN assertions a ON a.id=ef.assertion_id "
                "LEFT JOIN fetches f ON f.id=a.fetch_id "
                "WHERE ef.entity_id=? AND ef.field='summary'",
                (lab["id"],),
            ).fetchone()
            source_urls = [selected[0]] if selected and selected[0] else []
            if con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='summary_passages'"
            ).fetchone():
                source_urls.extend(
                    row[0]
                    for row in con.execute(
                        "SELECT DISTINCT f.final_url FROM summary_passages p "
                        "JOIN assertions a ON a.id=p.assertion_id "
                        "JOIN fetches f ON f.id=a.fetch_id "
                        "JOIN entity_fields ef ON ef.entity_id=p.lab_id AND ef.field='summary' "
                        "WHERE p.lab_id=? AND ef.priority<100 ORDER BY f.final_url",
                        (lab["id"],),
                    )
                )
            field(
                "lab",
                ref,
                lab,
                "research_summary",
                expected,
                lab["summary"],
                status,
                f"Text similarity {similarity:.3f}; "
                f"selected sources {', '.join(dict.fromkeys(source_urls)) or 'none'}. "
                "Semantic accuracy is not automatically scored.",
            )
        related_ids = [lab["id"]] + [
            link["researcher_id"] for link in links if link["lab_id"] == lab["id"]
        ]
        contact_rows = []
        for eid in related_ids:
            contact_rows.extend(
                dict(row)
                for row in con.execute(
                    "SELECT c.kind,c.value,f.final_url FROM contact_routes c "
                    "JOIN assertions a ON a.id=c.assertion_id "
                    "LEFT JOIN fetches f ON f.id=a.fetch_id WHERE c.entity_id=?",
                    (eid,),
                )
            )
        if ref["contact_url"]:
            expected_contact = {url_key(u) for u in urls(ref["contact_url"])}
            accepted_email = [
                r
                for r in contact_rows
                if r["kind"] == "email"
                and r["final_url"]
                and (url_key(r["final_url"]) in expected_urls | lab_urls(lab))
            ]
            pi_profile_urls = {
                url_key(person["official_profile"])
                for person in people
                if person["id"] in related_ids and person["official_profile"]
            }
            pi_email = [
                r
                for r in contact_rows
                if r["kind"] == "email" and url_key(r["final_url"]) in pi_profile_urls
            ]
            direct_contacts = [
                r
                for r in contact_rows
                if r["kind"] != "email" and url_key(r["value"]) in expected_contact
            ]
            contact_status = (
                "match"
                if direct_contacts
                else "accepted_official_email_alternative"
                if accepted_email
                else "pi_profile_email_requires_review"
                if pi_email
                else "missing"
            )
            field(
                "lab",
                ref,
                lab,
                "contact",
                ref["contact_url"],
                "; ".join(r["value"] for r in contact_rows),
                contact_status,
                "Email alternatives require a route attached to this lab/leader "
                "and a supporting official/group page.",
            )
        field(
            "lab",
            ref,
            lab,
            "active_status",
            ref["active_status"],
            lab["active_status"],
            "unknown" if lab["active_status"] == "unknown" else None,
        )
        for key in ("city", "country"):
            field("lab", ref, lab, key, ref[key], "", "not_implemented")

    negatives = []
    for name in NEGATIVES:
        matching = [p for p in people if name_key(p["name"]) == name_key(name)]
        status = []
        for person in matching:
            member = (
                con.execute(
                    "SELECT 1 FROM affiliations WHERE entity_id=? "
                    "AND organization_id='cambridge-genetics' "
                    "AND valid_until IS NULL",
                    (person["id"],),
                ).fetchone()
                is not None
            )
            state = [
                r[0]
                for r in con.execute(
                    "SELECT p.scope_status FROM processing_state p JOIN source_entity_mappings m "
                    "ON m.candidate_id=p.candidate_id WHERE m.entity_id=? "
                    "AND p.organization_id='cambridge-genetics'",
                    (person["id"],),
                )
            ]
            status.append(
                {
                    "entity_id": person["id"],
                    "member": member,
                    "scope": state,
                    "leader_links": sum(r["researcher_id"] == person["id"] for r in links),
                }
            )
        negatives.append(
            {
                "name": name,
                "records": status,
                "pass": bool(status)
                and all(
                    not r["member"] and not r["leader_links"] and "excluded" in r["scope"]
                    for r in status
                ),
            }
        )

    lab_ids = {m["entity"]["id"] for m in lab_matches if m["entity"]}
    person_ids = {m["entity"]["id"] for m in person_matches if m["entity"]}
    member_ids = {
        r[0]
        for r in con.execute(
            "SELECT entity_id FROM affiliations "
            "WHERE organization_id='cambridge-genetics' AND valid_until IS NULL"
        )
    }
    resolved_labs = {
        link["lab_id"]
        for link in links
        if link["lab_id"] in lab_ids and link["researcher_id"] in person_ids
    }
    stats = {}
    for kind, key in sorted({(r["kind"], r["field"]) for r in field_rows}):
        subset = [r for r in field_rows if r["kind"] == kind and r["field"] == key]
        stats[f"{kind}.{key}"] = {
            "reference_values": len(subset),
            "statuses": dict(Counter(r["status"] for r in subset)),
        }
    checks = [
        {
            "check": "core_lab_identity_coverage",
            "actual": len(lab_ids),
            "expected": len(reference_labs),
        },
        {
            "check": "core_researcher_identity_coverage",
            "actual": len(person_ids),
            "expected": len(reference_people),
        },
        {
            "check": "positive_researcher_department_membership",
            "actual": len(person_ids & member_ids),
            "expected": len(reference_people),
        },
        {
            "check": "lab_leadership_population",
            "actual": len(resolved_labs),
            "expected": len(reference_labs),
        },
        {
            "check": "negative_scope_controls",
            "actual": sum(r["pass"] for r in negatives),
            "expected": len(NEGATIVES),
        },
    ]
    for key in ("orcid", "openalex_id"):
        observed = stats.get("researcher." + key, {})
        checks.append(
            {
                "check": "researcher_" + key,
                "actual": observed.get("statuses", {}).get("match", 0),
                "expected": observed.get("reference_values", 0),
            }
        )
    for check in checks:
        check["pass"] = check["actual"] == check["expected"]
    read_only_integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
    con.close()
    unchanged = before == digest(database)
    if not unchanged:
        raise RuntimeError(
            "Database changed during read-only evaluation; results require a stable snapshot"
        )
    reference_unchanged = reference_hash == digest(reference)
    if not reference_unchanged:
        raise RuntimeError("Reference workbook changed during evaluation")
    summary = {
        "evaluated_at": datetime.now(UTC).isoformat(),
        "reference": str(reference),
        "reference_sha256": reference_hash,
        "database": str(database),
        "database_sha256": before,
        "database_unchanged": unchanged,
        "reference_unchanged": reference_unchanged,
        "integrity": read_only_integrity,
        "reference_counts": {
            "lab_rows": len(records["laboratories"]),
            "core_labs": len(reference_labs),
            "exploratory_or_negative_labs": len(exploratory),
            "researchers": len(reference_people),
        },
        "database_counts": {"labs": len(labs), "researchers": len(people)},
        "checks": checks,
        "field_results": stats,
        "negative_controls": negatives,
        "unlinked_labs": [
            {"reference_name": match["reference"]["lab_name"], "entity_id": match["entity"]["id"]}
            for match in lab_matches
            if match["entity"] and match["entity"]["id"] not in resolved_labs
        ],
        "positive_researchers_without_membership": [
            match["reference"]["full_name"]
            for match in person_matches
            if match["entity"] and match["entity"]["id"] not in member_ids
        ],
        "summary_extraction_flags": {
            "contact_section_present": [
                match["reference"]["lab_name"]
                for match in lab_matches
                if match["entity"] and "contact details" in text_key(match["entity"]["summary"])
            ],
            "at_6000_character_limit": [
                match["reference"]["lab_name"]
                for match in lab_matches
                if match["entity"] and len(match["entity"]["summary"] or "") == 6000
            ],
        },
        "reference_orcid_checksums": {
            "valid": sum(orcid_valid(r["orcid"]) for r in reference_people),
            "total": len(reference_people),
        },
        "unpopulated_reference_sheets": [name for name, rows in sheets.items() if len(rows) <= 1],
        "notes": notes,
        "lab_identity_matches": lab_matches,
        "researcher_identity_matches": person_matches,
        "limitations": [
            "Lab leadership sheet is empty: relationship population is measured, "
            "not independent pair correctness.",
            "Researcher background cells and lab research-mode cells are blank, "
            "so no reference accuracy score is assigned.",
            "Bhatia row is reported separately according to the explicit scope notes "
            "and previous user instruction.",
            "Scientific summary paraphrases and different job-title wording "
            "require human assessment.",
            "ORCID checksums and OpenAlex ID presence do not establish identifier ownership.",
            "Reference names Durbiun, Russel and Saljie require transcription review; "
            "no corrections were applied.",
        ],
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    with (output / "field_comparisons.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(field_rows[0]))
        writer.writeheader()
        writer.writerows(field_rows)
    print(
        json.dumps(
            {
                key: summary[key]
                for key in ("reference_counts", "checks", "field_results", "database_unchanged")
            },
            indent=2,
        )
    )
    return all(check["pass"] for check in checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reference", type=Path, default=Path("tests/Genetics_reference_templates (1).xlsm")
    )
    parser.add_argument("--db", type=Path, default=Path("data/atlas.sqlite"))
    parser.add_argument(
        "--output", type=Path, default=Path("data/exports/genetics-reference-audit")
    )
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    passed = evaluate(args.reference, args.db, args.output)
    return 1 if args.strict and not passed else 0


if __name__ == "__main__":
    raise SystemExit(main())
