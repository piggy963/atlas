"""Select individual fields from explicit evidence while retaining every assertion."""

import hashlib
import json
import sqlite3

from atlas.db import new_id, now

POLICY_VERSION = "genetics-evidence-v1"
FIELD_COLUMNS = {
    "lab": {
        "name": "name",
        "website": "website",
        "research_title": "research_title",
        "summary": "summary",
    },
    "researcher": {
        "name": "name",
        "official_profile": "official_profile",
        "position": "position",
        "background": "background",
    },
}


def fingerprint(*parts) -> str:
    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def add_review(connection, candidate_id, entity_id, reason):
    if candidate_id:
        connection.execute(
            "INSERT OR IGNORE INTO review_items(id,candidate_id,entity_id,reason,created_at) "
            "VALUES (?,?,?,?,?)",
            (new_id(), candidate_id, entity_id, reason, now()),
        )


def decide(
    connection,
    organization_id,
    action,
    *,
    candidate_id=None,
    entity_id=None,
    method="automatic",
    rule_id=None,
    detail=None,
):
    detail = detail or {}
    key = fingerprint(organization_id, action, candidate_id, entity_id, method, rule_id, detail)
    connection.execute(
        "INSERT OR IGNORE INTO processing_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_id(),
            candidate_id,
            entity_id,
            organization_id,
            action,
            method,
            POLICY_VERSION,
            rule_id,
            json.dumps(detail),
            key,
            now(),
        ),
    )


def assertion(
    connection,
    entity_id,
    field,
    value,
    *,
    fetch_id=None,
    excerpt=None,
    evidence_type="source",
    rule=POLICY_VERSION,
    observed_at=None,
):
    stamp = observed_at or now()
    # Stable assertion IDs make processing the same observation idempotent.
    identity = fingerprint(entity_id, field, value, fetch_id, excerpt, evidence_type, rule)
    connection.execute(
        "INSERT OR IGNORE INTO assertions(id,entity_id,field,value_json,fetch_id,excerpt,"
        "evidence_type,rule_version,observed_at,review_status) "
        "VALUES (?,?,?,?,?,?,?,?,?,'verified')",
        (
            identity,
            entity_id,
            field,
            json.dumps(value),
            fetch_id,
            excerpt,
            evidence_type,
            rule,
            stamp,
        ),
    )
    return identity


def select_field(
    connection: sqlite3.Connection,
    entity_id: str,
    field: str,
    value: str,
    *,
    fetch_id=None,
    excerpt=None,
    evidence_type="source",
    priority=20,
    observed_at=None,
    rule=POLICY_VERSION,
    candidate_id=None,
) -> bool:
    entity = connection.execute("SELECT kind FROM entities WHERE id=?", (entity_id,)).fetchone()
    if not entity or field not in FIELD_COLUMNS.get(entity["kind"], {}):
        raise ValueError("Unsupported entity field")
    if not value.strip():
        return False
    aid = assertion(
        connection,
        entity_id,
        field,
        value,
        fetch_id=fetch_id,
        excerpt=excerpt,
        evidence_type=evidence_type,
        rule=rule,
        observed_at=observed_at,
    )
    previous = connection.execute(
        "SELECT ef.priority,a.*,f.requested_url FROM entity_fields ef "
        "JOIN assertions a ON a.id=ef.assertion_id LEFT JOIN fetches f ON f.id=a.fetch_id "
        "WHERE ef.entity_id=? AND ef.field=?",
        (entity_id, field),
    ).fetchone()
    if previous:
        if previous["id"] == aid:
            return True
        incoming = connection.execute("SELECT * FROM assertions WHERE id=?", (aid,)).fetchone()
        if previous["priority"] > priority or (
            previous["priority"] == priority and previous["observed_at"] > incoming["observed_at"]
        ):
            return False
        if previous["priority"] == priority and previous["value_json"] != json.dumps(value):
            incoming_url = (
                connection.execute(
                    "SELECT requested_url FROM fetches WHERE id=?",
                    (fetch_id,),
                ).fetchone()
                if fetch_id
                else None
            )
            if previous["requested_url"] != (incoming_url[0] if incoming_url else None):
                add_review(connection, candidate_id, entity_id, f"Conflicting evidence for {field}")
                return False
    connection.execute(
        "INSERT INTO entity_fields VALUES (?,?,?,?) ON CONFLICT(entity_id,field) DO UPDATE "
        "SET assertion_id=excluded.assertion_id,priority=excluded.priority",
        (entity_id, field, aid, priority),
    )
    table = "labs" if entity["kind"] == "lab" else "researchers"
    column = FIELD_COLUMNS[entity["kind"]][field]
    connection.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (value, entity_id))
    return True


def override_field(connection, entity_id, field, value, reason):
    if not reason.strip():
        raise ValueError("Manual override requires a reason")
    with connection:
        # A newer explicit manual correction may replace an earlier manual correction.
        connection.execute(
            "DELETE FROM entity_fields WHERE entity_id=? AND field=?", (entity_id, field)
        )
        select_field(
            connection,
            entity_id,
            field,
            value,
            excerpt=reason,
            evidence_type="manual",
            priority=100,
            rule="manual-field-v1",
        )
