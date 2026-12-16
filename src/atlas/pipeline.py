"""Transactional candidate ingestion. No automatic canonical merges or retirements."""

import json
import sqlite3
from pathlib import Path

from atlas.config import Source
from atlas.db import new_id, now
from atlas.discovery import PARSER_VERSION, Candidate, canonical_url, parse_directory
from atlas.evidence import snapshot_config
from atlas.fetch import AccessBlocked, Fetcher, Page, cache_page


def ingest(
    connection: sqlite3.Connection,
    source: Source,
    record: Candidate,
    fetch_id: str,
    observed_at: str,
) -> str:
    previous = connection.execute(
        "SELECT id,last_seen_at,payload_json FROM candidates WHERE source_id=? AND source_key=?",
        (source.id, record.source_key),
    ).fetchone()
    candidate_id = previous["id"] if previous else new_id()
    payload = record.model_dump_json()
    connection.execute(
        "INSERT INTO candidates VALUES (?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source_id,source_key) DO UPDATE SET "
        "name=CASE WHEN excluded.last_seen_at>=candidates.last_seen_at THEN excluded.name "
        "ELSE candidates.name END,"
        "url=CASE WHEN excluded.last_seen_at>=candidates.last_seen_at THEN excluded.url "
        "ELSE candidates.url END,"
        "payload_json=CASE WHEN excluded.last_seen_at>=candidates.last_seen_at "
        "THEN excluded.payload_json ELSE candidates.payload_json END,"
        "latest_fetch_id=CASE WHEN excluded.last_seen_at>=candidates.last_seen_at "
        "THEN excluded.latest_fetch_id ELSE candidates.latest_fetch_id END,"
        "first_seen_at=MIN(candidates.first_seen_at,excluded.first_seen_at),"
        "last_seen_at=MAX(candidates.last_seen_at,excluded.last_seen_at)",
        (
            candidate_id,
            source.id,
            record.source_key,
            record.kind,
            record.name,
            record.url,
            payload,
            observed_at,
            observed_at,
            fetch_id,
        ),
    )
    connection.execute(
        "INSERT OR IGNORE INTO candidate_observations VALUES (?,?,?,?)",
        (candidate_id, fetch_id, payload, record.excerpt),
    )
    for field, value in record.fields.items():
        connection.execute(
            "INSERT INTO assertions(id,candidate_id,field,value_json,fetch_id,excerpt,"
            "evidence_type,rule_version,observed_at) VALUES (?,?,?,?,?,?,'source',?,?)",
            (
                new_id(),
                candidate_id,
                field,
                json.dumps(value),
                fetch_id,
                record.excerpt,
                PARSER_VERSION,
                observed_at,
            ),
        )
    for leader in record.leaders:
        connection.execute(
            "INSERT OR IGNORE INTO leadership_observations VALUES (?,?,?,?)",
            (candidate_id, fetch_id, leader.model_dump_json(), PARSER_VERSION),
        )
    if not previous or (
        observed_at >= previous["last_seen_at"] and previous["payload_json"] != payload
    ):
        connection.execute(
            "INSERT OR IGNORE INTO review_items(id,candidate_id,reason,created_at) "
            "VALUES (?,?,?,?)",
            (new_id(), candidate_id, "Confirm identity and independent group leadership", now()),
        )
    return candidate_id


def discover(
    connection: sqlite3.Connection,
    source: Source,
    cache: Path,
    html_path: Path | None = None,
    observed_at: str | None = None,
) -> dict:
    mode = "replay" if html_path else "live"
    if html_path and not observed_at:
        raise ValueError("Replay requires the original capture time (--observed-at)")
    run_id = new_id()
    config_hash = snapshot_config(connection, source.model_dump())
    connection.execute(
        "INSERT INTO collection_runs(id,source_id,started_at,status,mode,config_hash,"
        "parser_version) VALUES (?,?,?,'running',?,?,?)",
        (
            run_id,
            source.id,
            now(),
            mode,
            config_hash,
            PARSER_VERSION,
        ),
    )
    connection.commit()
    issues = []
    status = "success"
    pages = rows = 0
    accepted = excluded = rejected = 0
    all_live = True
    records: list[tuple[Candidate, str, str]] = []
    visited: set[str] = set()
    seen_keys: set[str] = set()
    pending = list(dict.fromkeys([source.url, *source.pages]))
    url = pending.pop(0)
    try:
        if not html_path and (not source.enabled or not source.access_reviewed):
            raise AccessBlocked(
                "Live source disabled or access review pending in source configuration"
            )
        with Fetcher(source, cache) as fetcher:
            for _ in range(source.max_pages):
                if canonical_url(url) in visited:
                    raise ValueError("Pagination loop detected")
                visited.add(canonical_url(url))
                try:
                    if html_path:
                        body = html_path.read_bytes()
                        digest, path = cache_page(cache, body)
                        page = Page(
                            url,
                            url,
                            str(observed_at),
                            200,
                            digest,
                            path,
                            "text/html",
                            body.decode("utf-8"),
                        )
                    else:
                        page = fetcher.fetch(url)
                except Exception as error:
                    connection.execute(
                        "INSERT INTO fetches"
                        "(id,run_id,requested_url,observed_at,error,acquisition) "
                        "VALUES (?,?,?,?,?,?)",
                        (new_id(), run_id, url, now(), str(error), mode),
                    )
                    connection.commit()
                    raise
                fetch_id = new_id()
                all_live = all_live and page.acquisition == "live" and mode == "live"
                connection.execute(
                    "INSERT INTO fetches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        fetch_id,
                        run_id,
                        page.requested_url,
                        page.final_url,
                        page.observed_at,
                        page.status_code,
                        page.content_hash,
                        page.cache_path,
                        page.content_type,
                        None,
                        page.acquisition if mode == "live" else "replay",
                    ),
                )
                connection.commit()
                if page.status_code != 200:
                    raise ValueError(f"Directory returned HTTP {page.status_code}")
                if "html" not in page.content_type:
                    raise ValueError(f"Expected HTML; received {page.content_type}")
                parsed = parse_directory(page.text, source, page.final_url)
                pages += 1
                rows += parsed.rows_seen
                accepted += parsed.accepted_rows
                excluded += parsed.excluded_rows
                rejected += parsed.rejected_rows
                if not parsed.candidates:
                    raise ValueError(
                        "Unsupported layout or JavaScript-only directory: "
                        "zero static records; review selectors/source"
                    )
                if parsed.rejected_rows:
                    issues.append(f"{parsed.rejected_rows} unparsed rows at {url}")
                if parsed.issues:
                    issues.append(f"Record mapping problems at {url}: {json.dumps(parsed.issues)}")
                new_keys = {r.source_key for r in parsed.candidates} - seen_keys
                if not new_keys:
                    raise ValueError("Pagination returned no new identities")
                page_keys: set[str] = set()
                for record in parsed.candidates:
                    if record.source_key in seen_keys or record.source_key in page_keys:
                        issues.append(f"Duplicate source identity: {record.source_key}")
                        continue
                    page_keys.add(record.source_key)
                    records.append((record, fetch_id, page.observed_at))
                seen_keys.update(page_keys)
                if not parsed.next_url:
                    if html_path and pending:
                        issues.append(
                            "Replay includes one page only; "
                            "configured static pages were not captured"
                        )
                        break
                    if not pending:
                        break
                    url = pending.pop(0)
                    continue
                if html_path:
                    issues.append("Replay includes one page only; next page was not captured")
                    break
                url = parsed.next_url
            else:
                if parsed.next_url or pending:
                    issues.append("Pagination cap reached before directory completed")
        observed_count = accepted if source.parser == "html_records" else len(records)
        if observed_count < source.min_records:
            issues.append(f"Below configured minimum: {observed_count} < {source.min_records}")
        if issues:
            status = "partial"
    except Exception as error:
        issues.append(f"{type(error).__name__}: {error}")
        status = (
            "partial" if records else ("blocked" if isinstance(error, AccessBlocked) else "failed")
        )
    # Raw fetch observations survive parsing errors. Candidate writes are atomic.
    try:
        with connection:
            for record, fetch_id, captured_at in records:
                ingest(connection, source, record, fetch_id, captured_at)
            connection.execute(
                "UPDATE collection_runs SET finished_at=?,status=?,pages=?,rows_seen=?,"
                "candidates_seen=?,issues_json=? WHERE id=?",
                (now(), status, pages, rows, len(records), json.dumps(issues), run_id),
            )
            if status == "success" and all_live:
                connection.execute(
                    "UPDATE sources SET last_success_at=? WHERE id=?", (now(), source.id)
                )
    except Exception as error:
        with connection:
            connection.execute(
                "UPDATE collection_runs SET finished_at=?,status='failed',issues_json=? WHERE id=?",
                (now(), json.dumps([*issues, f"Ingestion rolled back: {error}"]), run_id),
            )
        raise
    return {
        "run_id": run_id,
        "status": status,
        "pages": pages,
        "rows_seen": rows,
        "accepted_rows": accepted,
        "excluded_rows": excluded,
        "rejected_rows": rejected,
        "candidates": len(records),
        "issues": issues,
    }
