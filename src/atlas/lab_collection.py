"""Bounded cross-site lab enrichment; collection never changes canonical fields."""

import json
import re
from urllib.parse import urlsplit

import httpx

from atlas.config import ProfileConfig
from atlas.db import new_id, now
from atlas.descriptions import extract_description, principal, relevant_links, url_key
from atlas.evidence import add_review, snapshot_config
from atlas.fetch import AccessBlocked, Fetcher

VERSION = "profile-description-v3"


def enrich_labs(connection, source, cache, limit, *, candidate_id=None):
    from atlas.profiles import parse_profile

    if (
        candidate_id
        and not connection.execute(
            "SELECT 1 FROM candidates WHERE id=? AND source_id=? AND kind='lab'",
            (candidate_id, source.id),
        ).fetchone()
    ):
        raise ValueError("Candidate is not a lab in this source")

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
            VERSION,
        ),
    )
    connection.commit()
    candidates = connection.execute(
        "SELECT c.* FROM candidates c LEFT JOIN lab_enrichment_checks e ON e.candidate_id=c.id "
        "WHERE c.source_id=? AND c.kind='lab' AND (? IS NULL OR c.id=?) "
        "ORDER BY COALESCE(e.checked_at,''),c.id LIMIT ?",
        (source.id, candidate_id, candidate_id, limit),
    ).fetchall()
    result = dict(
        run_id=run_id,
        processed=0,
        complete=0,
        incomplete=0,
        failed=0,
        skipped=0,
        pages=0,
        facts=0,
        issues=[],
        labs=[],
    )
    blocked = set()
    with Fetcher(source, cache, external=True) as fetcher:
        for candidate in candidates:
            payload = json.loads(candidate["payload_json"])["fields"]
            leader = payload.get("listed_leader", "")
            identities = [
                v
                for v in (leader, payload.get("lab_name"), payload.get("researcher_name"))
                if isinstance(v, str) and v
            ]
            candidate_payload = json.loads(candidate["payload_json"])
            identities.extend(
                r["name"] for r in candidate_payload.get("leaders", []) if r.get("name")
            )
            mapping = connection.execute(
                "SELECT entity_id FROM source_entity_mappings WHERE candidate_id=?",
                (candidate["id"],),
            ).fetchone()
            start = candidate["url"]
            if not start and mapping:
                person = connection.execute(
                    "SELECT r.name,r.official_profile FROM lab_leadership l JOIN researchers r "
                    "ON r.id=l.researcher_id WHERE l.lab_id=? AND l.valid_until IS NULL",
                    (mapping[0],),
                ).fetchone()
                if person:
                    start = person["official_profile"]
                    identities.append(person["name"])
            role = source.profile.role if candidate["url"] else "researcher"
            if (
                source.parser != "html_records"
                and start
                and urlsplit(start).hostname not in source.allowed_hosts
            ):
                role = "lab_website"
            if start and urlsplit(start).hostname in source.profile.lab_site_hosts:
                role = "lab_website"
            queue = [(0, 0, url_key(start), role)] if start else []
            seen = set()
            reasons = [] if start else ["missing_url"]
            pages = successes = descriptions = 0
            fallback = False
            last_fid = None
            obtained_title = payload.get("research_title", "")
            while queue and pages < source.crawl.max_pages:
                queue.sort()
                priority, depth, url, page_role = queue.pop(0)
                if url in seen:
                    continue
                seen.add(url)
                if urlsplit(url).hostname in blocked:
                    reasons.append("blocked_page")
                    continue
                pages += 1
                fid = new_id()
                page = None
                try:
                    page = fetcher.fetch(url)
                    last_fid = fid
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
                        raise ValueError(f"HTTP {page.status_code} / {page.content_type}")
                    final = url_key(page.final_url)
                    if final != url and final in seen:
                        continue
                    seen.add(final)
                    successes += 1
                    root = principal(page.text)
                    heading = root.select_one(source.profile.identity_selector)
                    heading_text = heading.get_text(" ", strip=True) if heading else ""
                    context = page_role == "lab_website" or (
                        source.parser != "html_records"
                        and page_role == "institutional_group"
                        and bool(re.search(r"\b(lab|laboratory|group)\b", heading_text, re.I))
                    )
                    page_profile = source.profile if depth == 0 else ProfileConfig(role=page_role)
                    for pattern in page_profile.review_patterns:
                        if re.search(pattern, root.get_text(" ", strip=True)):
                            with connection:
                                add_review(
                                    connection,
                                    candidate["id"],
                                    mapping[0] if mapping else None,
                                    "Profile status or scope requires review",
                                )
                    paragraphs, method = extract_description(
                        page.text,
                        trusted=context,
                        identities=identities,
                        profile=page_profile,
                        crawl=source.crawl,
                    )
                    # A PI profile may supply only passages explicitly describing lab research.
                    if not candidate["url"] and depth == 0:
                        from atlas.descriptions import SIGNAL

                        paragraphs = [p for p in paragraphs if SIGNAL.search(p)]
                    if paragraphs:
                        descriptions += 1
                        fallback |= method == "fallback"
                    with connection:
                        connection.execute(
                            "INSERT INTO description_observations VALUES (?,?,?,?,?,?,?)",
                            (
                                candidate["id"],
                                fid,
                                final,
                                method,
                                json.dumps(paragraphs),
                                page.observed_at,
                                VERSION,
                            ),
                        )
                        if depth == 0 and candidate["url"]:
                            try:
                                facts = parse_profile(
                                    page.text,
                                    "lab",
                                    candidate["name"],
                                    profile=source.profile,
                                    base_url=page.final_url,
                                )
                            except ValueError:
                                facts = {}
                            for field, (value, quote) in facts.items():
                                if field == "research_description":
                                    continue
                                connection.execute(
                                    "INSERT INTO assertions"
                                    "(id,candidate_id,field,value_json,fetch_id,"
                                    "excerpt,evidence_type,rule_version,observed_at) "
                                    "VALUES (?,?,?,?,?,?,'source',?,?)",
                                    (
                                        new_id(),
                                        candidate["id"],
                                        field,
                                        json.dumps(value),
                                        fid,
                                        quote,
                                        VERSION,
                                        page.observed_at,
                                    ),
                                )
                                result["facts"] += 1
                                if field == "research_title":
                                    obtained_title = value
                    links = relevant_links(
                        page.text,
                        page.final_url,
                        identities=identities,
                        role=page_role,
                        profile=page_profile,
                    )
                    if depth < source.crawl.max_depth:
                        for rank, link, explicit in links:
                            if link not in seen:
                                # Same-site links inherit the established lab identity.
                                same_host = (
                                    urlsplit(link).hostname == urlsplit(page.final_url).hostname
                                )
                                link_role = (
                                    page_role if same_host and not explicit else "lab_website"
                                )
                                if (
                                    urlsplit(link).hostname in source.allowed_hosts
                                    and urlsplit(link).hostname not in source.profile.lab_site_hosts
                                ):
                                    link_role = "institutional_group"
                                queue.append((rank, depth + 1, link, link_role))
                    elif any(link not in seen for _, link, _ in links):
                        reasons.append("exhausted_traversal_budget")
                except (ValueError, OSError, AccessBlocked, httpx.HTTPError) as error:
                    reason = (
                        "blocked_page" if isinstance(error, AccessBlocked) else "unavailable_page"
                    )
                    reasons.append(reason)
                    result["issues"].append(
                        {"lab": candidate["name"], "url": url, "reason": str(error)}
                    )
                    if isinstance(error, AccessBlocked) and error.host_wide:
                        blocked.add(error.host or urlsplit(url).hostname)
                    if page is None:
                        with connection:
                            connection.execute(
                                "INSERT INTO fetches"
                                "(id,run_id,requested_url,observed_at,error,acquisition) "
                                "VALUES (?,?,?,?,?,'live')",
                                (fid, run_id, url, now(), str(error)),
                            )
            if any(link not in seen for _, _, link, _ in queue):
                reasons.append("exhausted_traversal_budget")
            if not descriptions:
                reasons.append("no_relevant_passage")
            title = obtained_title
            if not title or not title.strip():
                reasons.append("missing_title")
            complete = bool(descriptions and title and title.strip())
            result["pages"] += pages
            result["processed"] += bool(successes)
            result["failed"] += not bool(successes)
            result["complete"] += complete
            result["incomplete"] += not complete
            reasons = list(dict.fromkeys(reasons))
            record = {
                "candidate_id": candidate["id"],
                "name": candidate["name"],
                "complete": complete,
                "fallback_assisted": fallback,
                "pages": pages,
                "description_sources": descriptions,
                "reasons": reasons,
            }
            result["labs"].append(record)
            with connection:
                connection.execute(
                    "INSERT INTO lab_enrichment_checks VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(candidate_id) DO UPDATE SET run_id=excluded.run_id,"
                    "checked_at=excluded.checked_at,outcome=excluded.outcome,"
                    "reasons_json=excluded.reasons_json,pages=excluded.pages",
                    (
                        candidate["id"],
                        run_id,
                        now(),
                        "complete" if complete else "incomplete",
                        json.dumps(reasons),
                        pages,
                    ),
                )
                if last_fid:
                    connection.execute(
                        "INSERT INTO profile_checks VALUES (?,?,?,?) ON CONFLICT(candidate_id) "
                        "DO UPDATE SET fetch_id=excluded.fetch_id,"
                        "checked_at=excluded.checked_at,status=excluded.status",
                        (candidate["id"], last_fid, now(), "success" if complete else "failed"),
                    )
                if not complete:
                    add_review(
                        connection,
                        candidate["id"],
                        mapping[0] if mapping else None,
                        "Research description incomplete",
                    )
                    if not successes:
                        add_review(connection, candidate["id"], None, "Profile extraction failed")
                else:
                    connection.execute(
                        "UPDATE review_items SET status='resolved',resolved_at=?,resolution=? "
                        "WHERE candidate_id=? AND status='open' AND reason IN "
                        "('Research description incomplete','Profile extraction failed')",
                        (now(), VERSION, candidate["id"]),
                    )
    with connection:
        connection.execute(
            "UPDATE collection_runs SET status=?,finished_at=?,pages=?,"
            "candidates_seen=?,issues_json=? WHERE id=?",
            (
                "partial" if result["incomplete"] or result["issues"] else "success",
                now(),
                result["pages"],
                len(candidates),
                json.dumps(result["issues"]),
                run_id,
            ),
        )
    return result
