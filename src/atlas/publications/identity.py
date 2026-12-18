"""Independent author discovery; benchmark answers are read only afterwards."""

import hashlib
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from atlas.db import now
from atlas.publications.extraction import author_id, doi, identifiers, normalized, orcid
from atlas.publications.http import Unavailable
from atlas.publications.matching import (
    author_orcids,
    choose_context_match,
    directory_context,
    primary_orcid,
)
from atlas.publications.storage import observation, review


def name_matches(author, names):
    variants = [author.get("display_name", ""), *(author.get("display_name_alternatives") or [])]

    def without_initials(value):
        return normalized(
            " ".join(word for word in re.split(r"[\s.]+", value or "") if len(word) != 1)
        )

    return bool({without_initials(n) for n in names} & {without_initials(n) for n in variants})


def profile_evidence(http, person):
    found = {"authors": [], "orcids": [], "dois": [], "pages": [], "errors": [], "texts": []}
    queue = [(person["official_profile"], 0)] if person.get("official_profile") else []
    queue += [(url, 1) for url in person.get("identity_links", []) if url]
    # Reviewed ORCID profile URLs are identifiers themselves, even if the HTML UI is unavailable.
    for url in person.get("reviewed_profiles", []):
        if urlsplit(url).hostname in ("orcid.org", "www.orcid.org") and orcid(url):
            found["orcids"].append(orcid(url))
    visited = set()
    processed = set()
    used_pages = attempts = 0
    depth_limit = http.settings.identity_depth
    while (
        queue
        and used_pages < http.settings.identity_pages
        and attempts < 2 * http.settings.identity_pages
    ):
        url, depth = queue.pop(0)
        key = url.rstrip("/").split("#", 1)[0]
        if key in visited or depth > depth_limit:
            continue
        visited.add(key)
        attempts += 1
        used_pages += 1
        try:
            doc = http.get(url, days=http.settings.author_days, html=True)
            final = doc.final_url.rstrip("/").split("#", 1)[0]
            if final in processed:
                used_pages -= 1
                continue
            # Redirect aliases must not consume a second content-page slot.
            visited.add(final)
            processed.add(final)
            data = identifiers(doc.text, doc.final_url, names=person.get("identity_names", []))
            for field in ("authors", "orcids", "dois"):
                found[field] = sorted(set(found[field] + data[field]))
            found["pages"].append({**doc.evidence(), "depth": depth})
            found["texts"].append(data["text"])
            if depth < depth_limit:
                links = sorted(
                    data["links"],
                    key=lambda target: (
                        urlsplit(target).hostname == urlsplit(doc.final_url).hostname,
                        target.rstrip("/") in {v.rstrip("/") for v, _ in queue},
                        target,
                    ),
                )
                queue.extend((link, depth + 1) for link in links)
        except Unavailable as error:
            found["errors"].append(str(error))
    found["traversal_exhausted"] = bool(queue)
    found["remaining_links"] = list(
        dict.fromkeys(url for url, _ in queue if url.rstrip("/") not in visited)
    )
    return found


def discover_author(main, http, person, *, use_verified=True):
    names = [person["name"]] + [
        r[0]
        for r in main.execute(
            "SELECT value FROM entity_aliases WHERE entity_id=? AND kind='name'", (person["id"],)
        )
    ]
    supplementary = http.settings.identity_sources.get(person.get("official_profile"), {})
    names += supplementary.get("names", [])
    context = directory_context(main, person)
    enriched = {
        **person,
        "identity_names": names,
        "identity_links": [
            *supplementary.get("profiles", []),
            *[lab["website"] for lab in context["labs"] if lab.get("website")],
        ],
        "reviewed_profiles": supplementary.get("profiles", []),
    }
    evidence = profile_evidence(http, enriched)
    evidence["directory_context"] = context
    if supplementary:
        evidence["reviewed_supplementary_sources"] = supplementary
    profile_text = " ".join(evidence.get("texts", []))
    # Existing accepted identifiers may be reused, but read-only independent inspection skips them.
    verified = (
        list(
            main.execute(
                "SELECT scheme,value FROM external_identifiers WHERE entity_id=? AND "
                "verification_status='verified'",
                (person["id"],),
            )
        )
        if use_verified
        else []
    )
    for scheme, value in verified:
        if scheme in ("openalex", "openalex_id") and (aid := author_id(value)):
            evidence["authors"] = sorted(set(evidence["authors"] + [aid]))
        elif scheme == "orcid" and (oid := orcid(value)):
            evidence["orcids"] = sorted(set(evidence["orcids"] + [oid]))
    candidates = {}
    for aid in evidence["authors"]:
        author, doc = http.api("authors/" + aid, days=http.settings.author_days)
        candidates[aid] = (author, doc.evidence(), "explicit_openalex")
    for oid in evidence["orcids"]:
        try:
            data, doc = http.api(
                "authors",
                {"filter": "orcid:https://orcid.org/" + oid, "per_page": 10},
                days=http.settings.author_days,
            )
        except Unavailable as error:
            evidence["errors"].append(str(error))
            continue
        if len(data.get("results") or []) == 1:
            a = data["results"][0]
            candidates[author_id(a["id"])] = (a, doc.evidence(), "profile_orcid")
    strong = []
    for aid, (a, source, method) in candidates.items():
        if not aid or not name_matches(a, names):
            continue
        known = author_orcids(a)
        observed = set(evidence["orcids"])
        if observed and known and not observed.intersection(known):
            continue
        # Preserve the API's primary ID and the independently observed alternate IDs as evidence.
        oid = primary_orcid(a)
        if not oid and len(known.intersection(observed)) == 1:
            oid = next(iter(known.intersection(observed)))
        strong.append((aid, oid, method, source))
    evidence["candidates"] = [
        {
            "id": aid,
            "name": a.get("display_name"),
            "orcid": primary_orcid(a),
            "observed_orcids": sorted(author_orcids(a)),
            "method": method,
        }
        for aid, (a, _, method) in candidates.items()
    ]
    if len(strong) == 1:
        aid, oid, method, source = strong[0]
        if not evidence["authors"] or set(evidence["authors"]) == {aid}:
            evidence.update(
                method=method, api=source, resolved_orcids=sorted(author_orcids(candidates[aid][0]))
            )
            return aid, oid, evidence
    if strong or evidence["authors"]:
        evidence["reason"] = "Conflicting or mismatched explicit author identifiers"
        return None, None, evidence
    data, doc = http.api(
        "authors", {"search": person["name"], "per_page": 20}, days=http.settings.author_days
    )
    results = list(data.get("results") or [])
    total = (data.get("meta") or {}).get("count", len(results))
    # Check every result for common names, up to a reproducible 100-record search budget.
    for page in range(2, min(5, (total + 19) // 20) + 1):
        extra, _ = http.api(
            "authors",
            {"search": person["name"], "per_page": 20, "page": page},
            days=http.settings.author_days,
        )
        results.extend(extra.get("results") or [])
    relevant = {
        author_id(a.get("id")): a
        for a in results
        if author_id(a.get("id")) and name_matches(a, names)
    }
    evidence["search"] = doc.evidence()
    evidence["search_complete"] = total <= 100
    evidence["search_total"] = total
    supported = []
    for aid, a in relevant.items():
        evidence["candidates"].append(
            {
                "id": aid,
                "name": a.get("display_name"),
                "orcid": primary_orcid(a),
                "method": "name_search",
            }
        )
    if evidence["dois"] and relevant:
        filters = (
            "authorships.author.id:"
            + "|".join(sorted(relevant))
            + ",doi:"
            + "|".join("https://doi.org/" + d for d in evidence["dois"][:20])
        )
        try:
            works, work_doc = http.api(
                "works", {"filter": filters, "per_page": 50}, days=http.settings.work_days
            )
            shared = {aid: set() for aid in relevant}
            for work in works.get("results", []):
                d = doi(work.get("doi"))
                if d not in evidence["dois"]:
                    continue
                if work.get("is_authors_truncated") or work.get("is_authorships_truncated"):
                    work, _ = http.api(
                        "works/" + work["id"].rsplit("/", 1)[-1], days=http.settings.work_days
                    )
                for entry in work.get("authorships") or []:
                    aid = author_id((entry.get("author") or {}).get("id"))
                    if aid in shared:
                        shared[aid].add(d)
            supported = [
                (aid, primary_orcid(relevant[aid]), sorted(dois), work_doc.evidence())
                for aid, dois in shared.items()
                if dois
            ]
        except Unavailable as error:
            evidence["errors"].append(str(error))
    if len(supported) == 1:
        aid, oid, shared, source = supported[0]
        evidence.update(
            method="name_exact_doi",
            matched_dois=shared,
            api=source,
            resolved_orcids=sorted(author_orcids(relevant[aid])),
        )
        return aid, oid, evidence
    if len(supported) > 1:
        evidence["reason"] = "Multiple authors share independently listed publications"
        return None, None, evidence
    aid, method, ranking = choose_context_match(list(relevant.values()), context, profile_text)
    evidence["candidate_checks"] = ranking
    if aid and (total <= 100 or method != "unique_name_reviewed_directory"):
        evidence.update(method=method, resolved_orcids=sorted(author_orcids(relevant[aid])))
        return aid, primary_orcid(relevant[aid]), evidence
    reasons = []
    if not evidence["orcids"]:
        reasons.append("no_profile_orcid")
    if not evidence["dois"]:
        reasons.append("no_profile_doi")
    if len(relevant) > 1:
        reasons.append("ambiguous_name_candidates")
    if not relevant:
        reasons.append("no_name_compatible_author")
    if evidence.get("traversal_exhausted"):
        reasons.append("traversal_budget_exhausted")
    if total > 100:
        reasons.append("author_search_budget_exhausted")
    evidence["reason"] = "Insufficient distinguishing identity evidence"
    evidence["reasons"] = reasons
    return None, None, evidence


def accept_identity(main, db, person, aid, oid, evidence, *, manual=False):
    related_orcids = set(evidence.get("resolved_orcids", [])) | ({oid} if oid else set())
    for row in main.execute(
        "SELECT scheme,value FROM external_identifiers WHERE entity_id=? "
        "AND verification_status='disputed'",
        (person["id"],),
    ):
        matches = (
            row["scheme"] in ("openalex", "openalex_id")
            and author_id(row["value"]) == aid
            or row["scheme"] == "orcid"
            and oid
            and orcid(row["value"]) in related_orcids
        )
        if matches and not manual:
            review(db, "Previously disputed author identifier", evidence, researcher=person["id"])
            return False
    existing = list(
        main.execute(
            "SELECT scheme,value FROM external_identifiers WHERE entity_id=? AND "
            "verification_status='verified'",
            (person["id"],),
        )
    )
    for scheme, value in existing:
        expected = (
            aid if scheme in ("openalex", "openalex_id") else oid if scheme == "orcid" else None
        )
        actual = (
            author_id(value)
            if scheme in ("openalex", "openalex_id")
            else orcid(value)
            if scheme == "orcid"
            else None
        )
        if (
            expected
            and actual
            and expected != actual
            and not (scheme == "orcid" and actual in related_orcids)
        ):
            review(
                db, "Conflicting existing verified identifier", evidence, researcher=person["id"]
            )
            return False
    other = main.execute(
        "SELECT entity_id FROM external_identifiers WHERE scheme='openalex' "
        "AND value=? AND entity_id<>?",
        (aid, person["id"]),
    ).fetchone()
    if other:
        review(
            db,
            "OpenAlex author already belongs to another researcher",
            evidence,
            researcher=person["id"],
        )
        return False
    if oid:
        owner = main.execute(
            "SELECT entity_id FROM external_identifiers WHERE scheme='orcid' AND "
            "value=? AND entity_id<>?",
            (oid, person["id"]),
        ).fetchone()
        if owner:
            review(
                db, "ORCID already belongs to another researcher", evidence, researcher=person["id"]
            )
            return False
    other = db.execute(
        "SELECT id FROM researcher_refs WHERE openalex_id=? AND id<>? AND "
        "identity_status IN ('verified','manual')",
        (aid, person["id"]),
    ).fetchone()
    if other:
        review(
            db,
            "Author assigned to another publication researcher",
            evidence,
            researcher=person["id"],
        )
        return False
    # Mirror first. Main IDs are persisted only after benchmark checks (or an explicit review).
    with db:
        db.execute(
            "UPDATE researcher_refs SET "
            "openalex_id=?,orcid=?,identity_status=?,evidence_json=?,updated_at=? "
            "WHERE id=?",
            (
                aid,
                oid,
                "manual" if manual else "verified",
                json.dumps(evidence),
                now(),
                person["id"],
            ),
        )
    return True


def persist_identifiers(main, db):
    origin = str(Path(main.execute("PRAGMA database_list").fetchone()[2]).resolve())
    with main:
        for r in db.execute(
            "SELECT * FROM researcher_refs WHERE identity_status IN "
            "('verified','manual') AND benchmark_status NOT IN "
            "('conflict','missing')"
        ):
            if r["source_database"] != origin:
                continue
            for scheme, value in (("openalex", r["openalex_id"]), ("orcid", r["orcid"])):
                if value:
                    main.execute(
                        "INSERT INTO external_identifiers(entity_id,scheme,value,verification_s"
                        "tatus) VALUES (?,?,?,?) ON CONFLICT(scheme,value) DO UPDATE SET "
                        "verification_status=excluded.verification_status WHERE "
                        "external_identifiers.entity_id=excluded.entity_id",
                        (r["id"], scheme, value, "verified"),
                    )
    with db:
        db.execute(
            "UPDATE reviews SET status='resolved',resolution=? WHERE status='open' "
            "AND reason IN ('No unique independently supported author match',"
            "'Identity evidence unavailable','Independent identity benchmark missing') "
            "AND researcher_id IN (SELECT id FROM researcher_refs WHERE "
            "identity_status IN ('verified','manual') AND "
            "benchmark_status IN ('match','manual','not_checked'))",
            ("Resolved by subsequent independently supported identity evidence",),
        )


def resolve(main, db, http, people):
    result = []
    for p in people:
        previous = db.execute("SELECT * FROM researcher_refs WHERE id=?", (p["id"],)).fetchone()
        if previous["identity_status"] == "manual":
            result.append(
                {
                    "id": p["id"],
                    "name": p["name"],
                    "status": "manual",
                    "openalex_id": previous["openalex_id"],
                }
            )
            continue
        try:
            aid, oid, evidence = discover_author(main, http, p)
            observation(db, p["id"], aid, "matched" if aid else "unresolved", evidence)
            accepted = aid and accept_identity(main, db, p, aid, oid, evidence)
            if not accepted:
                with db:
                    db.execute(
                        "UPDATE researcher_refs SET identity_status='unresolved' WHERE id=?",
                        (p["id"],),
                    )
                review(
                    db,
                    evidence.get("reason", "Identity requires review"),
                    evidence,
                    researcher=p["id"],
                )
            result.append(
                {
                    "id": p["id"],
                    "name": p["name"],
                    "status": "verified" if accepted else "unresolved",
                    "openalex_id": aid if accepted else None,
                }
            )
        except (Unavailable, ValueError) as error:
            evidence = {"error": str(error)}
            observation(db, p["id"], None, "unavailable", evidence)
            review(db, "Identity evidence unavailable", evidence, researcher=p["id"])
            result.append(
                {"id": p["id"], "name": p["name"], "status": "unavailable", "error": str(error)}
            )
    return result


def workbook_people(path):
    "Read the independent OOXML workbook without executing macros or"
    "changing it."
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    import posixpath

    with zipfile.ZipFile(path) as z:
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            strings = ["".join(x.itertext()) for x in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        targets = {
            x.attrib["Id"]: x.attrib["Target"]
            for x in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        }
        sheets = ET.fromstring(z.read("xl/workbook.xml")).find("s:sheets", ns)
        sheet = next(s for s in sheets if s.attrib["name"] == "researchers")
        target = targets[
            sheet.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]
        ]
        root = ET.fromstring(z.read(posixpath.normpath(posixpath.join("xl", target))))
        header = None
        result = []
        for row in root.findall("s:sheetData/s:row", ns):
            cells = {}
            for cell in row.findall("s:c", ns):
                node = cell.find("s:v", ns)
                value = node.text if node is not None else ""
                if cell.attrib.get("t") == "s":
                    value = strings[int(value)] if value else ""
                elif cell.attrib.get("t") == "inlineStr":
                    value = "".join(cell.find("s:is", ns).itertext())
                cells[re.sub(r"\d", "", cell.attrib["r"])] = value
            if "researcher_id" in cells.values() and "full_name" in cells.values():
                header = cells
                continue
            if header:
                record = {label: cells.get(col, "") for col, label in header.items()}
                if re.fullmatch(r"RES\d+", record.get("researcher_id", "")):
                    result.append(record)
    return result


def benchmark(main, db, path):
    before = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    expected = workbook_people(path)
    people = list(main.execute("SELECT id,name,official_profile FROM researchers"))
    rows = []
    with db:
        for ref in expected:
            matched = [
                p
                for p in people
                if (p["official_profile"] or "").rstrip("/")
                == (ref.get("official_profile_url") or "").rstrip("/")
            ]
            if len(matched) != 1:
                matched = [
                    p for p in people if normalized(p["name"]) == normalized(ref["full_name"])
                ]
            p = matched[0] if len(matched) == 1 else None
            actual = (
                db.execute("SELECT * FROM researcher_refs WHERE id=?", (p["id"],)).fetchone()
                if p
                else None
            )
            status = "missing"
            if actual and actual["identity_status"] in ("verified", "manual"):
                status = (
                    "match"
                    if author_id(ref["openalex_id"]) == actual["openalex_id"]
                    and orcid(ref["orcid"]) == actual["orcid"]
                    else "conflict"
                )
                if actual["identity_status"] == "manual" and actual["benchmark_status"] == "manual":
                    status = "manual"
            if actual:
                db.execute(
                    "UPDATE researcher_refs SET benchmark_status=? WHERE id=?",
                    (status, actual["id"]),
                )
            rows.append(
                {
                    "name": ref["full_name"],
                    "researcher_id": p["id"] if p else None,
                    "status": status,
                    "expected_openalex": author_id(ref["openalex_id"]),
                    "actual_openalex": actual["openalex_id"] if actual else None,
                    "expected_orcid": orcid(ref["orcid"]),
                    "actual_orcid": actual["orcid"] if actual else None,
                }
            )
    for r in rows:
        if r["status"] in ("missing", "conflict") and r["researcher_id"]:
            review(
                db,
                "Independent identity benchmark " + r["status"],
                r,
                researcher=r["researcher_id"],
            )
    assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == before
    return {
        "reference_sha256": before,
        "pass": all(r["status"] in ("match", "manual") for r in rows),
        "rows": rows,
        "counts": {
            s: sum(r["status"] == s for r in rows)
            for s in ("match", "missing", "conflict", "manual")
        },
    }


def inspect_identities(main, http, people):
    """Discover independently without inserting identifiers, observations or review rows."""
    rows = []
    for person in people:
        try:
            aid, oid, evidence = discover_author(main, http, person, use_verified=False)
            rows.append(
                {
                    "id": person["id"],
                    "name": person["name"],
                    "openalex_id": aid,
                    "orcid": oid,
                    "status": "identified" if aid and oid else "unresolved",
                    "evidence": evidence,
                }
            )
        except (Unavailable, ValueError) as error:
            rows.append(
                {
                    "id": person["id"],
                    "name": person["name"],
                    "openalex_id": None,
                    "orcid": None,
                    "status": "unavailable",
                    "error": str(error),
                }
            )
    return rows


def compare_inspection(main, rows, path):
    """The independent reference is evaluated after discovery, without a database write."""
    before = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    people = list(main.execute("SELECT id,name,official_profile FROM researchers"))
    actual = {row["id"]: row for row in rows}
    comparisons = []
    for ref in workbook_people(path):
        matched = [
            p
            for p in people
            if (p["official_profile"] or "").rstrip("/")
            == (ref.get("official_profile_url") or "").rstrip("/")
        ]
        if len(matched) != 1:
            matched = [p for p in people if normalized(p["name"]) == normalized(ref["full_name"])]
        row = actual.get(matched[0]["id"]) if len(matched) == 1 else None
        status = "unresolved"
        if row and row.get("openalex_id") and row.get("orcid"):
            status = (
                "match"
                if row["openalex_id"] == author_id(ref["openalex_id"])
                and row["orcid"] == orcid(ref["orcid"])
                else "conflict"
            )
        comparisons.append(
            {
                "name": ref["full_name"],
                "status": status,
                "openalex_id": row.get("openalex_id") if row else None,
                "orcid": row.get("orcid") if row else None,
                "expected_openalex_id": author_id(ref["openalex_id"]),
                "expected_orcid": orcid(ref["orcid"]),
            }
        )
    assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == before
    return {
        "reference_sha256": before,
        "pass": all(r["status"] == "match" for r in comparisons),
        "rows": comparisons,
        "counts": {
            s: sum(r["status"] == s for r in comparisons)
            for s in ("match", "unresolved", "conflict")
        },
    }
