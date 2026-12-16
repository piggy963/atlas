"""Bounded profile collection and extraction from explicit page structure."""

import json
import re
import sqlite3
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from atlas.config import Source
from atlas.db import new_id, now
from atlas.descriptions import extract_description, principal
from atlas.evidence import add_review, snapshot_config
from atlas.fetch import AccessBlocked, Fetcher
from atlas.mapping import extract_mapping
from atlas.processing import normalize_name

PROFILE_VERSION = "profile-v2"


def section_text(heading) -> str:
    chunks = []
    for element in heading.next_elements:
        if getattr(element, "name", None) in ("h1", "h2", "h3"):
            break
        if isinstance(element, str) and element.strip():
            chunks.append(element.strip())
    return " ".join(chunks)[:6000]


def parse_profile(
    html: str, kind: str, expected_name: str, *, profile=None, base_url=""
) -> dict[str, tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    main = principal(html, profile.content_selector) if profile else soup.select_one("main")
    if kind == "lab":
        main = principal(html, profile.content_selector if profile else None)
    if kind != "lab" and (not main or not main.select_one("h1")):
        raise ValueError("Profile has no identifiable main heading")
    title = main.select_one(profile.identity_selector if profile else "h1")
    heading = title.get_text(" ", strip=True) if title else ""
    facts = {}
    if kind == "researcher":
        if normalize_name(heading) != normalize_name(expected_name):
            raise ValueError("Profile heading does not match candidate identity")
        facts["name"] = (re.sub(r"^(professor|prof\.?|dr\.?)\s+", "", heading, flags=re.I), heading)
    elif re.search(r"\b(group|lab|laboratory)\b", heading, re.I):
        facts["lab_name"] = (heading, heading)
    for node in main.select("h2,h3"):
        label = node.get_text(" ", strip=True).casefold()
        field = None
        if label in ("research", "research interests"):
            field = "research_description" if kind == "lab" else None
        elif label in ("about", "biography") and kind == "researcher":
            field = "about"
        if field:
            text = section_text(node)
            if text:
                facts[field] = (text, text)
    # Contact extraction stays within the profile's main content. Multiple
    # different mailboxes are ambiguous and are not silently assigned.
    emails = {
        a["href"][7:].split("?")[0].strip(): str(a) for a in main.select("a[href^='mailto:']")
    }
    text = main.get_text(" ", strip=True)
    for match in re.finditer(
        r"\bEmail\s*:\s*([\w.+-]+\s*(?:@|\bat\b)\s*[\w.-]+\.[a-z]{2,})", text, re.I
    ):
        email = re.sub(r"\s+at\s+", "@", match.group(1), flags=re.I).replace(" ", "")
        emails[email] = match.group(0)
    emails = {
        e: quote
        for e, quote in emails.items()
        if re.fullmatch(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", e)
        and not e.lower().startswith(("info@", "enquiries@", "hidden@", "admin@"))
    }
    if len(emails) == 1:
        email = next(iter(emails))
        facts["contact_email"] = (email, emails[email])
    if kind == "lab":
        facts.pop("research_description", None)
        paragraphs, _ = extract_description(html, trusted=True, profile=profile)
        if paragraphs:
            text = "\n\n".join(paragraphs)
            facts["research_description"] = (text, text)
    if profile:
        for key, mapping in profile.field_mappings.items():
            value = extract_mapping(main, mapping, base_url)
            if isinstance(value, str) and value:
                facts[key] = (value, value)
    if not facts:
        raise ValueError("Profile contains no supported evidence fields")
    return facts


def enrich_profiles(
    connection: sqlite3.Connection,
    source: Source,
    cache: Path,
    limit: int = 10,
    *,
    candidate_id: str | None = None,
) -> dict:
    if not 1 <= limit <= 100:
        raise ValueError("Profile limit must be between 1 and 100")
    if not source.enabled or not source.access_reviewed:
        raise ValueError("Source is not enabled for live collection")
    if source.kind == "labs":
        from atlas.lab_collection import enrich_labs

        return enrich_labs(connection, source, cache, limit, candidate_id=candidate_id)
    if candidate_id:
        raise ValueError("Targeted enrichment currently supports labs only")
    candidates = connection.execute(
        "SELECT c.* FROM candidates c LEFT JOIN profile_checks p ON p.candidate_id=c.id "
        "WHERE c.source_id=? ORDER BY COALESCE(p.checked_at,''),c.id",
        (source.id,),
    ).fetchall()
    run_id = new_id()
    connection.execute(
        "INSERT INTO collection_runs"
        "(id,source_id,started_at,status,mode,config_hash,parser_version) "
        "VALUES (?,?,?,'running','live',?,?)",
        (
            run_id,
            source.id,
            now(),
            snapshot_config(connection, source.model_dump()),
            PROFILE_VERSION,
        ),
    )
    connection.commit()
    result = {"run_id": run_id, "processed": 0, "failed": 0, "skipped": 0, "facts": 0}
    issues = []
    attempted = 0
    with Fetcher(source, cache, external=True) as fetcher:
        for candidate in candidates:
            url = candidate["url"]
            if not url:
                result["skipped"] += 1
                continue
            if attempted >= limit:
                break
            attempted += 1
            fid = new_id()
            page = None
            try:
                page = fetcher.fetch(url)
                with connection:
                    connection.execute(
                        "INSERT INTO fetches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            fid,
                            run_id,
                            url,
                            page.final_url,
                            page.observed_at,
                            page.status_code,
                            page.content_hash,
                            page.cache_path,
                            page.content_type,
                            None,
                            page.acquisition,
                        ),
                    )
                if page.status_code != 200 or "html" not in page.content_type:
                    raise ValueError(
                        f"Profile returned HTTP {page.status_code} / {page.content_type}"
                    )
                facts = parse_profile(
                    page.text,
                    candidate["kind"],
                    candidate["name"],
                    profile=source.profile,
                    base_url=page.final_url,
                )
                with connection:
                    for field, (value, excerpt) in facts.items():
                        exists = connection.execute(
                            "SELECT 1 FROM assertions WHERE candidate_id=? AND fetch_id=? "
                            "AND field=? AND rule_version=?",
                            (candidate["id"], fid, field, PROFILE_VERSION),
                        ).fetchone()
                        if not exists:
                            connection.execute(
                                "INSERT INTO assertions"
                                "(id,candidate_id,field,value_json,fetch_id,excerpt,"
                                "evidence_type,rule_version,observed_at) "
                                "VALUES (?,?,?,?,?,?,'source',?,?)",
                                (
                                    new_id(),
                                    candidate["id"],
                                    field,
                                    json.dumps(value),
                                    fid,
                                    excerpt,
                                    PROFILE_VERSION,
                                    page.observed_at,
                                ),
                            )
                    connection.execute(
                        "INSERT INTO profile_checks VALUES (?,?,?,'success') "
                        "ON CONFLICT(candidate_id) DO UPDATE SET fetch_id=excluded.fetch_id,"
                        "checked_at=excluded.checked_at,status=excluded.status",
                        (candidate["id"], fid, now()),
                    )
                    connection.execute(
                        "UPDATE review_items SET status='resolved',resolved_at=?,resolution=? "
                        "WHERE candidate_id=? AND reason='Profile extraction failed' "
                        "AND status='open'",
                        (now(), PROFILE_VERSION, candidate["id"]),
                    )
                result["processed"] += 1
                result["facts"] += len(facts)
            except (ValueError, OSError, AccessBlocked, httpx.HTTPError) as error:
                result["failed"] += 1
                issues.append(f"{url}: {error}")
                with connection:
                    add_review(connection, candidate["id"], None, "Profile extraction failed")
                    if page is None:
                        connection.execute(
                            "INSERT INTO fetches"
                            "(id,run_id,requested_url,observed_at,error,acquisition) "
                            "VALUES (?,?,?,?,?,'live')",
                            (fid, run_id, url, now(), str(error)),
                        )
                    connection.execute(
                        "INSERT INTO profile_checks VALUES (?,?,?,'failed') "
                        "ON CONFLICT(candidate_id) DO UPDATE SET fetch_id=excluded.fetch_id,"
                        "checked_at=excluded.checked_at,status=excluded.status",
                        (candidate["id"], fid, now()),
                    )
                if isinstance(error, AccessBlocked):
                    break
    with connection:
        connection.execute(
            "UPDATE collection_runs SET status=?,finished_at=?,pages=?,"
            "candidates_seen=?,issues_json=? WHERE id=?",
            (
                "partial" if issues else "success",
                now(),
                attempted,
                result["processed"],
                json.dumps(issues),
                run_id,
            ),
        )
    result["issues"] = issues
    return result
