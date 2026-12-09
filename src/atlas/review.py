"""Explicit manual identity decisions; discovery never calls this module."""

import json
import sqlite3

from atlas.db import new_id, now


def accept_candidate(
    connection: sqlite3.Connection, candidate_id: str, reason: str, entity_id: str | None = None
) -> str:
    if not reason.strip():
        raise ValueError("An evidence-backed review reason is required")
    candidate = connection.execute(
        "SELECT * FROM candidates WHERE id=?", (candidate_id,)
    ).fetchone()
    if not candidate:
        raise ValueError("Unknown candidate")
    existing = connection.execute(
        "SELECT entity_id FROM source_entity_mappings WHERE candidate_id=?", (candidate_id,)
    ).fetchone()
    if existing:
        if entity_id and entity_id != existing["entity_id"]:
            raise ValueError(
                "Candidate already mapped; reassignment requires a separate reviewed merge"
            )
        with connection:
            open_review = connection.execute(
                "SELECT 1 FROM review_items WHERE candidate_id=? AND status='open'",
                (candidate_id,),
            ).fetchone()
            if open_review:
                connection.execute(
                    "INSERT INTO assertions(id,entity_id,field,value_json,fetch_id,excerpt,"
                    "evidence_type,rule_version,observed_at,review_status) "
                    "VALUES (?,?,'identity_reaffirmation',?,?,?,'manual','review-v1',?,'verified')",
                    (
                        new_id(),
                        existing["entity_id"],
                        json.dumps({"candidate_id": candidate_id, "reason": reason}),
                        candidate["latest_fetch_id"],
                        reason,
                        now(),
                    ),
                )
                connection.execute(
                    "UPDATE review_items SET status='resolved',resolved_at=?,resolution=? "
                    "WHERE candidate_id=? AND status='open'",
                    (now(), reason, candidate_id),
                )
        return existing["entity_id"]
    with connection:
        if entity_id:
            entity = connection.execute(
                "SELECT * FROM entities WHERE id=?", (entity_id,)
            ).fetchone()
            if not entity or entity["kind"] != candidate["kind"]:
                raise ValueError("Existing entity is missing or has a different kind")
        else:
            entity_id = new_id()
            connection.execute(
                "INSERT INTO entities VALUES (?,?,?,'verified')",
                (entity_id, candidate["kind"], now()),
            )
            if candidate["kind"] == "lab":
                connection.execute(
                    "INSERT INTO labs(id,name,website) VALUES (?,?,?)",
                    (entity_id, candidate["name"], candidate["url"]),
                )
            else:
                connection.execute(
                    "INSERT INTO researchers(id,name,official_profile) VALUES (?,?,?)",
                    (entity_id, candidate["name"], candidate["url"]),
                )
        assertion_id = new_id()
        connection.execute(
            "INSERT INTO assertions(id,entity_id,field,value_json,fetch_id,excerpt,"
            "evidence_type,rule_version,observed_at,review_status) "
            "VALUES (?,?,'identity_resolution',?,?,?,'manual','review-v1',?,'verified')",
            (
                assertion_id,
                entity_id,
                json.dumps({"candidate_id": candidate_id, "reason": reason}),
                candidate["latest_fetch_id"],
                reason,
                now(),
            ),
        )
        connection.execute(
            "INSERT INTO source_entity_mappings VALUES (?,?,?)",
            (candidate_id, entity_id, assertion_id),
        )
        # Copy only the reviewed identity fields. A listed leader name does not
        # create a verified person or leadership relationship.
        for field in ("name", "url"):
            evidence = connection.execute(
                "SELECT * FROM assertions WHERE candidate_id=? AND field=? "
                "ORDER BY observed_at DESC LIMIT 1",
                (candidate_id, field),
            ).fetchone()
            if evidence:
                connection.execute(
                    "INSERT INTO assertions(id,entity_id,field,value_json,fetch_id,excerpt,"
                    "evidence_type,rule_version,observed_at,review_status) "
                    "VALUES (?,?,?,?,?,?,'source',?,?,'verified')",
                    (
                        new_id(),
                        entity_id,
                        field,
                        evidence["value_json"],
                        evidence["fetch_id"],
                        evidence["excerpt"],
                        evidence["rule_version"],
                        evidence["observed_at"],
                    ),
                )
        connection.execute(
            "UPDATE review_items SET status='resolved',resolved_at=?,resolution=? "
            "WHERE candidate_id=? AND status='open'",
            (now(), reason, candidate_id),
        )
    return entity_id
