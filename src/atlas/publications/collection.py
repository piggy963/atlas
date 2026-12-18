"""Bounded newest-first selection with sourced abstracts and authorships."""

import json
import re
from datetime import UTC, date, datetime
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from atlas.db import now
from atlas.publications.extraction import (
    clean_abstract,
    doi,
    html_abstract,
    inverted_abstract,
    normalized,
)
from atlas.publications.http import Unavailable
from atlas.publications.storage import attempt, review


def work_id(work):
    value = (work.get("id") or "").rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"W\d+", value):
        raise ValueError("Invalid OpenAlex work ID")
    return value


def submitted_only(work):
    """OpenAlex can label repository preprints as articles; inspect version evidence."""
    primary = work.get("primary_location") or {}
    copies = [primary, *(work.get("locations") or [])]
    published = any(
        isinstance(loc, dict) and loc.get("version") in ("publishedVersion", "acceptedVersion")
        for loc in copies
    )
    return not published and (
        primary.get("version") == "submittedVersion"
        or work.get("type_crossref") == "posted-content"
    )


def abstract_observation(db, work, doc, text, method, extra=None):
    value = {
        "text": text,
        "source_url": doc.final_url,
        "method": method,
        "content_hash": doc.digest,
        "observed_at": doc.observed_at,
        "extra": extra or {},
    }
    with db:
        db.execute(
            "INSERT OR IGNORE INTO abstract_observations VALUES (?,?,?,?,?,?,?,?)",
            (
                str(uuid4()),
                work,
                text,
                doc.final_url,
                method,
                doc.digest,
                doc.observed_at,
                json.dumps(extra or {}),
            ),
        )
    return value


def locations(work):
    result = []
    for loc in [
        work.get("best_oa_location"),
        work.get("primary_location"),
        *(work.get("locations") or []),
    ]:
        if not isinstance(loc, dict):
            continue
        for key in ("landing_page_url", "pdf_url"):
            url = loc.get(key)
            if url and urlsplit(url).scheme in ("http", "https"):
                item = {
                    "url": url,
                    "kind": "pdf" if key == "pdf_url" else "landing",
                    "is_oa": loc.get("is_oa"),
                    "license": loc.get("license"),
                    "source": "openalex",
                }
                if item not in result:
                    result.append(item)
    for kind, url in (
        ("fulltext", (work.get("open_access") or {}).get("oa_url")),
        *[(k, v) for k, v in (work.get("content_urls") or {}).items()],
    ):
        if url:
            result.append(
                {
                    "url": url,
                    "kind": kind,
                    "is_oa": (work.get("open_access") or {}).get("is_oa"),
                    "license": None,
                    "source": "openalex",
                }
            )
    return result


def europe_abstract(http, work):
    ids = work.get("ids") or {}
    pmid = (ids.get("pmid") or "").rstrip("/").rsplit("/", 1)[-1]
    pmcid = (ids.get("pmcid") or "").rstrip("/").rsplit("/", 1)[-1]
    expected_doi = doi(work.get("doi"))
    query = (
        ("EXT_ID:" + pmid + " AND SRC:MED")
        if pmid
        else ("PMCID:" + pmcid)
        if pmcid
        else ('DOI:"' + expected_doi + '"')
        if expected_doi
        else None
    )
    if not query:
        return None
    url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urlencode(
        {"query": query, "format": "json", "resultType": "core", "pageSize": 10}
    )
    doc = http.get(url, days=http.settings.work_days)
    values = doc.json().get("resultList", {}).get("result", [])
    matches = []
    for r in values:
        identifier_match = (
            (pmid and r.get("id") == pmid and r.get("source") == "MED")
            or (pmcid and r.get("pmcid") == pmcid)
            or (expected_doi and doi(r.get("doi")) == expected_doi)
        )
        if not identifier_match or (
            expected_doi and r.get("doi") and doi(r["doi"]) != expected_doi
        ):
            continue
        if r.get("title") and normalized(r["title"]) != normalized(
            work.get("title") or work.get("display_name")
        ):
            continue
        matches.append(r)
    if len(matches) != 1:
        return None
    record = matches[0]
    text = clean_abstract(record.get("abstractText"))
    if not text:
        return None
    return text, doc, record


def get_abstract(db, http, work, work_doc):
    wid = work_id(work)
    cached = db.execute(
        "SELECT * FROM abstract_observations WHERE work_id=? ORDER BY "
        "observed_at DESC,rowid DESC LIMIT 1",
        (wid,),
    ).fetchone()
    if cached and not http.refresh:
        http.stats["cache_hits"] += 1
        return {
            "text": cached["text"],
            "source_url": cached["source_url"],
            "method": cached["method"],
            "content_hash": cached["content_hash"],
            "observed_at": cached["observed_at"],
            "extra": json.loads(cached["extra_json"]),
        }, []
    text = inverted_abstract(work.get("abstract_inverted_index"))
    if text:
        return abstract_observation(db, wid, work_doc, text, "openalex_inverted_index"), []
    errors = []
    try:
        epmc = europe_abstract(http, work)
        if epmc:
            text, doc, record = epmc
            extra = {
                "mesh": record.get("meshHeadingList", {}).get("meshHeading", []),
                "links": record.get("fullTextUrlList", {}).get("fullTextUrl", []),
            }
            return abstract_observation(db, wid, doc, text, "europe_pmc", extra), errors
    except (Unavailable, ValueError) as error:
        errors.append(str(error))
    urls = list(
        dict.fromkeys(
            location["url"]
            for location in locations(work)
            if location["kind"] == "landing"
            and not re.search(r"\.pdf(?:\?|$)", location["url"], re.I)
        )
    )
    for url in urls[: http.settings.abstract_pages]:
        try:
            doc = http.get(url, days=http.settings.work_days, html=True)
            found = html_abstract(
                doc.text, work.get("title") or work.get("display_name"), doi(work.get("doi"))
            )
            if found:
                text, method = found
                return abstract_observation(db, wid, doc, text, method), errors
            errors.append("No matching credible abstract: " + url)
        except Unavailable as error:
            errors.append(str(error))
    if cached:
        return {
            "text": cached["text"],
            "source_url": cached["source_url"],
            "method": cached["method"],
            "content_hash": cached["content_hash"],
            "observed_at": cached["observed_at"],
            "extra": json.loads(cached["extra_json"]),
        }, errors
    return None, errors


def add_terms(db, pid, work, abstract):
    db.execute("DELETE FROM publication_terms WHERE publication_id=? AND source='openalex'", (pid,))
    entries = []
    for namespace in ("topic", "keyword", "mesh"):
        for value in (
            work.get({"topic": "topics", "keyword": "keywords", "mesh": "mesh"}[namespace], [])
            or []
        ):
            label = value.get("display_name") or value.get("descriptor_name")
            identifier = value.get("id") or value.get("descriptor_ui") or normalized(label)
            if identifier and label:
                entries.append(
                    (
                        namespace,
                        identifier,
                        label,
                        "openalex",
                        value.get("score"),
                        value.get("qualifiers", []),
                        value,
                    )
                )
    for value in abstract.get("extra", {}).get("mesh", []):
        label = value.get("descriptorName")
        identifier = value.get("descriptorUi") or value.get("descriptorUI") or normalized(label)
        if label and identifier:
            entries.append(
                (
                    "mesh",
                    identifier,
                    label,
                    "europe_pmc",
                    None,
                    value.get("meshQualifierList", {}).get("meshQualifier", []),
                    value,
                )
            )
    for namespace, identifier, label, source, score, qualifiers, attrs in entries:
        db.execute(
            "INSERT INTO terms VALUES (?,?,?) ON CONFLICT(namespace,id) DO UPDATE "
            "SET label=excluded.label",
            (namespace, identifier, label),
        )
        db.execute(
            "INSERT INTO publication_terms VALUES (?,?,?,?,?,?,?) ON "
            "CONFLICT(publication_id,namespace,term_id,source) DO UPDATE SET "
            "score=excluded.score,qualifiers_json=excluded.qualifiers_json,attribut"
            "es_json=excluded.attributes_json",
            (pid, namespace, identifier, source, score, json.dumps(qualifiers), json.dumps(attrs)),
        )


def store_work(db, work, abstract, doc, eligible_refs):
    wid = work_id(work)
    work_doi = doi(work.get("doi"))
    current = db.execute("SELECT * FROM publications WHERE openalex_id=?", (wid,)).fetchone()
    by_doi = (
        db.execute("SELECT * FROM publications WHERE doi=?", (work_doi,)).fetchone()
        if work_doi
        else None
    )
    if (current and current["doi"] and work_doi and current["doi"] != work_doi) or (
        by_doi and by_doi["openalex_id"] != wid
    ):
        review(
            db,
            "Conflicting publication identifiers",
            {"work": wid, "doi": work_doi},
            publication=wid,
        )
        return None
    pid = current["id"] if current else str(uuid4())
    ids = work.get("ids") or {}
    primary = work.get("primary_location") or {}
    with db:
        db.execute(
            "INSERT INTO publications VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON "
            "CONFLICT(openalex_id) DO UPDATE SET "
            "doi=COALESCE(excluded.doi,publications.doi),pmid=COALESCE(excluded.pmi"
            "d,publications.pmid),pmcid=COALESCE(excluded.pmcid,publications.pmcid)"
            ",title=excluded.title,published_on=excluded.published_on,work_type=exc"
            "luded.work_type,journal=excluded.journal,access_json=excluded.access_j"
            "son,abstract=excluded.abstract,abstract_source=excluded.abstract_sourc"
            "e,abstract_method=excluded.abstract_method,updated_at=excluded.updated"
            "_at",
            (
                pid,
                wid,
                work_doi,
                ids.get("pmid"),
                ids.get("pmcid"),
                work.get("title") or work.get("display_name"),
                work["publication_date"],
                work["type"],
                (primary.get("source") or {}).get("display_name"),
                json.dumps(work.get("open_access", {})),
                abstract["text"],
                abstract["source_url"],
                abstract["method"],
                now(),
            ),
        )
        for index, entry in enumerate(work.get("authorships") or [], 1):
            aid = ((entry.get("author") or {}).get("id") or "").rstrip("/").rsplit("/", 1)[-1]
            rid = eligible_refs.get(aid)
            if rid:
                db.execute(
                    "INSERT INTO authorships VALUES (?,?,?,?,?,?,?,?) ON "
                    "CONFLICT(publication_id,researcher_id) DO UPDATE SET "
                    "byline_index=excluded.byline_index,author_position=excluded.author_pos"
                    "ition,is_corresponding=excluded.is_corresponding,affiliations_json=exc"
                    "luded.affiliations_json,evidence_hash=excluded.evidence_hash",
                    (
                        pid,
                        rid,
                        aid,
                        index,
                        entry.get("author_position"),
                        entry.get("is_corresponding"),
                        json.dumps(
                            entry.get("affiliations") or entry.get("raw_affiliation_strings", [])
                        ),
                        doc.digest,
                    ),
                )
        db.execute("DELETE FROM locations WHERE publication_id=? AND source='openalex'", (pid,))
        for loc in locations(work):
            db.execute(
                "INSERT INTO locations VALUES (?,?,?,?,?,?) ON "
                "CONFLICT(publication_id,url,kind,source) DO UPDATE SET "
                "is_oa=excluded.is_oa,license=excluded.license",
                (pid, loc["url"], loc["kind"], loc["is_oa"], loc["license"], loc["source"]),
            )
        for loc in abstract.get("extra", {}).get("links", []):
            if loc.get("url"):
                db.execute(
                    "INSERT OR IGNORE INTO locations VALUES (?,?,?,?,?,?)",
                    (
                        pid,
                        loc["url"],
                        "fulltext",
                        loc.get("availability") == "Open access",
                        None,
                        "europe_pmc",
                    ),
                )
        add_terms(db, pid, work, abstract)
    return pid


def collect(db, http, people, run):
    rows = []
    eligible = {
        r["openalex_id"]: r["id"]
        for r in db.execute(
            "SELECT * FROM researcher_refs WHERE identity_status IN "
            "('verified','manual') AND benchmark_status NOT IN "
            "('missing','conflict')"
        )
    }
    for person in people:
        ref = db.execute("SELECT * FROM researcher_refs WHERE id=?", (person["id"],)).fetchone()
        if not ref or eligible.get(ref["openalex_id"]) != person["id"]:
            attempt(db, run, person["id"], None, "identity_unverified")
            rows.append(
                {
                    "id": person["id"],
                    "name": person["name"],
                    "selected": 0,
                    "status": "identity_unverified",
                }
            )
            continue
        selected = []
        seen = set()
        try:
            data, list_doc = http.api(
                "works",
                {
                    "filter": "authorships.author.id:"
                    + ref["openalex_id"]
                    + ",type:article|review",
                    "sort": "publication_date:desc",
                    "per_page": http.settings.max_works,
                },
                days=http.settings.work_list_days,
            )
            works = data.get("results", [])[: http.settings.max_works]
            works = sorted(
                works,
                key=lambda w: (w.get("publication_date") or "", w.get("id") or ""),
                reverse=True,
            )
            for work in works:
                wid = work_id(work)
                if wid in seen:
                    continue
                seen.add(wid)
                try:
                    published = date.fromisoformat(work.get("publication_date", ""))
                    if published > datetime.now(UTC).date():
                        raise ValueError("future date")
                except (ValueError, TypeError):
                    attempt(db, run, person["id"], wid, "ineligible_date")
                    continue
                if work.get("type") not in ("article", "review") or not (
                    work.get("title") or work.get("display_name")
                ):
                    attempt(db, run, person["id"], wid, "ineligible_type_or_title")
                    continue
                if submitted_only(work):
                    attempt(db, run, person["id"], wid, "excluded_preprint")
                    continue
                doc = list_doc
                if work.get("is_authors_truncated") or work.get("is_authorships_truncated"):
                    work, doc = http.api("works/" + wid, days=http.settings.work_days)
                authors = {
                    ((a.get("author") or {}).get("id") or "").rsplit("/", 1)[-1]
                    for a in (work.get("authorships") or [])
                }
                if ref["openalex_id"] not in authors:
                    attempt(db, run, person["id"], wid, "authorship_not_confirmed")
                    continue
                abstract, errors = get_abstract(db, http, work, doc)
                if not abstract:
                    attempt(db, run, person["id"], wid, "missing_abstract", json.dumps(errors))
                    continue
                pid = store_work(db, work, abstract, doc, eligible)
                if pid and pid not in selected:
                    selected.append(pid)
                    attempt(db, run, person["id"], wid, "selected", abstract["method"])
                elif not pid:
                    attempt(db, run, person["id"], wid, "publication_identifier_conflict")
                if len(selected) >= http.settings.max_publications:
                    break
            # Do not erase a previous selection when a refresh cannot recover enough records.
            if (
                selected
                or not db.execute(
                    "SELECT 1 FROM selections WHERE researcher_id=?", (person["id"],)
                ).fetchone()
            ):
                with db:
                    db.execute("DELETE FROM selections WHERE researcher_id=?", (person["id"],))
                    for rank, pid in enumerate(selected, 1):
                        db.execute(
                            "INSERT INTO selections VALUES (?,?,?,?)",
                            (person["id"], pid, rank, run),
                        )
            rows.append(
                {
                    "id": person["id"],
                    "name": person["name"],
                    "selected": len(selected),
                    "inspected": len(seen),
                    "status": "complete"
                    if len(selected) == http.settings.max_publications
                    else "insufficient_eligible_papers",
                    "budget_exhausted": len(seen) >= http.settings.max_works
                    and len(selected) < http.settings.max_publications,
                }
            )
        except (Unavailable, ValueError) as error:
            attempt(db, run, person["id"], None, "source_unavailable", str(error))
            rows.append(
                {
                    "id": person["id"],
                    "name": person["name"],
                    "selected": len(selected),
                    "status": "source_unavailable",
                    "error": str(error),
                }
            )
    return rows
