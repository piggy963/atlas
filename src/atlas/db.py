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


def report(connection: sqlite3.Connection) -> dict:
    from atlas.summaries import completeness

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
    return {
        "lab_completeness": completeness(connection),
        "counts": counts,
        "open_reviews": connection.execute(
            "SELECT COUNT(*) FROM review_items WHERE status='open'"
        ).fetchone()[0],
        "runs": [
            dict(row)
            for row in connection.execute(
                "SELECT id,source_id,status,mode,pages,rows_seen,candidates_seen,issues_json "
                "FROM collection_runs ORDER BY started_at DESC LIMIT 20"
            )
        ],
        "foreign_key_errors": [list(row) for row in connection.execute("PRAGMA foreign_key_check")],
        "integrity": connection.execute("PRAGMA integrity_check").fetchone()[0],
        "scope": [
            dict(row)
            for row in connection.execute(
                "SELECT organization_id,scope_status,COUNT(*) AS candidates FROM processing_state "
                "GROUP BY organization_id,scope_status"
            )
        ],
    }


def dump_report(connection: sqlite3.Connection) -> str:
    return json.dumps(report(connection), indent=2)
