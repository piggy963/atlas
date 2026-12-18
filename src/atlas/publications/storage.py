"""Independent publication schema and canonical researcher references."""

import hashlib
import json
import sqlite3
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from atlas.db import now
from atlas.scope import organization_ids, scoped_entities


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version TEXT PRIMARY KEY)")
    db.commit()
    for p in sorted(
        files("atlas").joinpath("publication_migrations").iterdir(), key=lambda p: p.name
    ):
        if (
            p.name.endswith(".sql")
            and not db.execute(
                "SELECT 1 FROM schema_migrations WHERE version=?", (p.name,)
            ).fetchone()
        ):
            try:
                db.executescript("BEGIN IMMEDIATE;\n" + p.read_text())
                db.execute("INSERT INTO schema_migrations VALUES (?)", (p.name,))
                db.commit()
            except Exception:
                db.rollback()
                db.close()
                raise
    return db


def researchers(main, organization=None, researcher=None, *, leaders=True):
    units = organization_ids(main, organization)
    scoped = scoped_entities(main, units)
    linked = {
        r[0]
        for r in main.execute(
            "SELECT DISTINCT ll.researcher_id FROM lab_leadership ll JOIN "
            "affiliations a ON a.entity_id=ll.lab_id WHERE a.organization_id IN ("
            + ",".join("?" for _ in units)
            + ")",
            tuple(units),
        )
    }
    result = []
    for r in main.execute(
        "SELECT r.*,e.review_status FROM researchers r JOIN entities e ON "
        "e.id=r.id ORDER BY r.name,r.id"
    ):
        if r["id"] not in scoped or (leaders and r["id"] not in linked):
            continue
        if researcher and r["id"] != researcher:
            continue
        if r["review_status"] == "excluded":
            continue
        result.append(dict(r))
    if researcher and not result:
        raise ValueError("Researcher is not in the requested scope")
    return result


def sync_refs(db, main, source_path, people):
    source_path = str(Path(source_path).resolve())
    valid = {r[0] for r in main.execute("SELECT id FROM researchers")}
    stale = {
        r[0]
        for r in db.execute(
            "SELECT id FROM researcher_refs WHERE source_database=?", (source_path,)
        )
    } - valid
    if stale:
        raise ValueError(
            "Publication researcher references no longer exist; reconcile Atlas "
            "redirects first: " + ",".join(sorted(stale))
        )
    with db:
        for p in people:
            old = db.execute(
                "SELECT source_database FROM researcher_refs WHERE id=?", (p["id"],)
            ).fetchone()
            if old and old[0] != source_path:
                raise ValueError(
                    "Researcher UUID is already associated with another Atlas database"
                )
            db.execute(
                "INSERT INTO researcher_refs(id,name,source_database,updated_at) "
                "VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "name=excluded.name,updated_at=excluded.updated_at",
                (p["id"], p["name"], source_path, now()),
            )


def review(db, reason, evidence, *, researcher=None, publication=None):
    db.execute(
        "INSERT OR IGNORE INTO "
        "reviews(researcher_id,publication_id,reason,evidence_json,created_at) "
        "VALUES (?,?,?,?,?)",
        (researcher, publication, reason, json.dumps(evidence), now()),
    )
    db.commit()


def observation(db, person, author, status, evidence):
    raw = json.dumps(evidence, sort_keys=True)
    fingerprint = hashlib.sha256((person + str(author) + status + raw).encode()).hexdigest()
    with db:
        db.execute(
            "INSERT OR IGNORE INTO identity_observations VALUES (?,?,?,?,?,?,?)",
            (str(uuid4()), person, author, status, raw, fingerprint, now()),
        )


def begin_run(db, operation, config):
    rid = str(uuid4())
    with db:
        db.execute(
            "INSERT INTO runs(id,operation,started_at,config_json) VALUES (?,?,?,?)",
            (rid, operation, now(), json.dumps(config)),
        )
    return rid


def finish_run(db, run, result):
    with db:
        db.execute(
            "UPDATE runs SET finished_at=?,status=?,summary_json=? WHERE id=?",
            (now(), result.get("status", "success"), json.dumps(result), run),
        )


def attempt(db, run, person, work, outcome, detail=""):
    with db:
        db.execute(
            "INSERT INTO attempts(run_id,researcher_id,work_id,outcome,detail,obser"
            "ved_at) VALUES (?,?,?,?,?,?)",
            (run, person, work, outcome, detail, now()),
        )
