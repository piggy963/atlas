"""SQLite connections and ordered, transactional SQL migrations."""

import json
import sqlite3
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from atlas.config import Registry


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return str(uuid4())


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def migrate(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    connection.commit()
    for migration in sorted(files("atlas").joinpath("migrations").iterdir(), key=lambda p: p.name):
        if not migration.name.endswith(".sql"):
            continue
        if connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version=?", (migration.name,)
        ).fetchone():
            continue
        # executescript otherwise commits an outstanding transaction implicitly.
        sql = migration.read_text(encoding="utf-8")
        try:
            connection.executescript("BEGIN IMMEDIATE;\n" + sql)
            connection.execute(
                "INSERT INTO schema_migrations VALUES (?, ?)", (migration.name, now())
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise


def sync_registry(connection: sqlite3.Connection, registry: Registry) -> None:
    with connection:
        for org in registry.organizations:
            connection.execute(
                "INSERT INTO organizations(id,name,kind,ror_id,website) VALUES (?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name,kind=excluded.kind,"
                "ror_id=COALESCE(excluded.ror_id,organizations.ror_id),website=excluded.website",
                (org.id, org.name, org.kind, org.ror_id, org.website),
            )
        for org in registry.organizations:
            connection.execute(
                "DELETE FROM organization_relations WHERE child_id=? AND relation='part_of'",
                (org.id,),
            )
            if org.parent_id:
                connection.execute(
                    "INSERT OR IGNORE INTO organization_relations VALUES (?,?,'part_of')",
                    (org.parent_id, org.id),
                )
        for source in registry.sources:
            connection.execute(
                "INSERT INTO sources(id,organization_id,kind,url,config_json,enabled) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "organization_id=excluded.organization_id,kind=excluded.kind,url=excluded.url,"
                "config_json=excluded.config_json,enabled=excluded.enabled",
                (
                    source.id,
                    source.organization_id,
                    source.kind,
                    source.url,
                    source.model_dump_json(),
                    source.enabled,
                ),
            )


def report(connection: sqlite3.Connection, organization=None, include_children=False) -> dict:
    from atlas.scope import organization_ids, scoped_entities
    from atlas.summaries import completeness

    units = organization_ids(connection, organization, include_children)
    entity_ids = scoped_entities(connection, units)

    counts = {}
    for table in (
        "organizations",
        "sources",
        "candidates",
        "labs",
        "researchers",
        "assertions",
        "lab_leadership",
        "processing_decisions",
        "processing_rules",
    ):
        counts[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    sources = [
        dict(r)
        for r in connection.execute("SELECT * FROM sources")
        if r["organization_id"] in units
    ]
    source_ids = {s["id"] for s in sources}
    candidate_ids = {
        r["id"]
        for r in connection.execute("SELECT id,source_id FROM candidates")
        if r["source_id"] in source_ids
    }
    if organization:
        counts["organizations"] = len(units)
        counts["sources"] = len(sources)
        source_ids = {s["id"] for s in sources}
        counts["candidates"] = sum(
            r["source_id"] in source_ids
            for r in connection.execute("SELECT source_id FROM candidates")
        )
        for table in ("labs", "researchers"):
            counts[table] = sum(
                r["id"] in entity_ids for r in connection.execute(f"SELECT id FROM {table}")
            )
        counts["lab_leadership"] = sum(
            r["lab_id"] in entity_ids
            for r in connection.execute("SELECT lab_id FROM lab_leadership")
        )
        counts["assertions"] = sum(
            r["entity_id"] in entity_ids or r["candidate_id"] in candidate_ids
            for r in connection.execute("SELECT entity_id,candidate_id FROM assertions")
        )
        for table in ("processing_decisions", "processing_rules"):
            counts[table] = sum(
                r[0] in units for r in connection.execute(f"SELECT organization_id FROM {table}")
            )
    return {
        "organization_ids": sorted(units),
        "configured_sources": [
            {
                "id": s["id"],
                "organization_id": s["organization_id"],
                "enabled": bool(s["enabled"]),
                "url": s["url"],
                "last_success_at": s["last_success_at"],
            }
            for s in sources
        ],
        "lab_completeness": completeness(connection, organization, include_children),
        "counts": counts,
        "coverage": [
            {
                "organization_id": unit,
                "configured_sources": sum(s["organization_id"] == unit for s in sources),
            }
            for unit in sorted(units)
        ],
        "open_reviews": sum(
            not organization
            or row["candidate_id"] in candidate_ids
            or row["entity_id"] in entity_ids
            for row in connection.execute("SELECT * FROM review_items WHERE status='open'")
        ),
        "unresolved_relationships": [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM review_items WHERE status='open' AND reason IN "
                "('Resolve listed leader identity',"
                "'Leadership changed; review historical relationship')"
            )
            if not organization
            or row["candidate_id"] in candidate_ids
            or row["entity_id"] in entity_ids
        ],
        "runs": [
            dict(row)
            for row in connection.execute(
                "SELECT r.id,r.source_id,r.status,r.mode,r.pages,r.rows_seen,"
                "r.candidates_seen,r.issues_json "
                "FROM collection_runs r JOIN sources s ON s.id=r.source_id "
                "WHERE s.organization_id IN (SELECT value FROM json_each(?)) "
                "ORDER BY r.started_at DESC LIMIT 20",
                (json.dumps(sorted(units)),),
            )
        ],
        "foreign_key_errors": [list(row) for row in connection.execute("PRAGMA foreign_key_check")],
        "integrity": connection.execute("PRAGMA integrity_check").fetchone()[0],
        "scope": [
            dict(row)
            for row in connection.execute(
                "SELECT organization_id,scope_status,COUNT(*) AS candidates FROM processing_state "
                "WHERE organization_id IN (SELECT value FROM json_each(?)) "
                "GROUP BY organization_id,scope_status",
                (json.dumps(sorted(units)),),
            )
        ],
    }


def dump_report(connection: sqlite3.Connection, organization=None, include_children=False) -> str:
    return json.dumps(report(connection, organization, include_children), indent=2)
