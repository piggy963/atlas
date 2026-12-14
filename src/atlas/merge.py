"""Explicit, audited merges for duplicate lab or researcher identities."""

import json

from atlas.db import now
from atlas.evidence import assertion, decide, select_field


def merge_entities(connection, old_id, target_id, organization_id, reason):
    if not reason.strip() or old_id == target_id:
        raise ValueError("Merge requires two different identities and a review reason")
    rows = {
        r["id"]: r
        for r in connection.execute("SELECT * FROM entities WHERE id IN (?,?)", (old_id, target_id))
    }
    if len(rows) != 2 or rows[old_id]["kind"] != rows[target_id]["kind"]:
        raise ValueError("Merge requires existing entities of the same kind")
    kind = rows[old_id]["kind"]
    if kind not in ("lab", "researcher"):
        raise ValueError("Only lab and researcher merges are supported")
    redirects = connection.execute(
        "SELECT * FROM entity_redirects WHERE old_id IN (?,?)", (old_id, target_id)
    ).fetchall()
    if redirects:
        if (
            len(redirects) == 1
            and redirects[0]["old_id"] == old_id
            and redirects[0]["canonical_id"] == target_id
        ):
            return target_id
        raise ValueError("Resolve redirects before merging")
    # Publication/tag/opportunity workflows are not implemented yet. Refuse a
    # merge with such dependencies rather than silently dropping future data.
    checks = (
        (("authorships", "researcher_id"),)
        if kind == "researcher"
        else (
            ("lab_publications", "lab_id"),
            ("lab_terms", "lab_id"),
            ("opportunities", "lab_id"),
            ("programme_participation", "lab_id"),
        )
    )
    for table, column in checks:
        if connection.execute(f"SELECT 1 FROM {table} WHERE {column}=?", (old_id,)).fetchone():
            raise ValueError(f"Merge with {table} dependencies needs a dedicated migration")
    old_orcids = {
        r[0]
        for r in connection.execute(
            "SELECT value FROM external_identifiers WHERE entity_id=? AND scheme='orcid'", (old_id,)
        )
    }
    target_orcids = {
        r[0]
        for r in connection.execute(
            "SELECT value FROM external_identifiers WHERE entity_id=? AND scheme='orcid'",
            (target_id,),
        )
    }
    if old_orcids and target_orcids and old_orcids != target_orcids:
        raise ValueError("Conflicting ORCIDs prohibit a merge")
    with connection:
        for field in connection.execute(
            "SELECT ef.field,ef.priority,a.* FROM entity_fields ef JOIN assertions a "
            "ON a.id=ef.assertion_id WHERE ef.entity_id=?",
            (old_id,),
        ).fetchall():
            if not connection.execute(
                "SELECT 1 FROM entity_fields WHERE entity_id=? AND field=?",
                (target_id, field["field"]),
            ).fetchone():
                select_field(
                    connection,
                    target_id,
                    field["field"],
                    json.loads(field["value_json"]),
                    fetch_id=field["fetch_id"],
                    excerpt=field["excerpt"],
                    evidence_type=field["evidence_type"],
                    priority=field["priority"],
                    observed_at=field["observed_at"],
                    rule=field["rule_version"],
                )
        for mapping in connection.execute(
            "SELECT candidate_id FROM source_entity_mappings WHERE entity_id=?", (old_id,)
        ).fetchall():
            aid = assertion(
                connection,
                target_id,
                "identity_resolution",
                {"candidate_id": mapping[0], "merged_from": old_id},
                excerpt=reason,
                evidence_type="manual",
                rule="manual-merge-v1",
            )
            connection.execute(
                "UPDATE source_entity_mappings SET entity_id=?,assertion_id=? WHERE candidate_id=?",
                (target_id, aid, mapping[0]),
            )
        for alias in connection.execute(
            "SELECT kind,value FROM entity_aliases WHERE entity_id=?", (old_id,)
        ):
            connection.execute(
                "INSERT OR IGNORE INTO entity_aliases VALUES (?,?,?)", (target_id, *alias)
            )
        table = "labs" if kind == "lab" else "researchers"
        old = connection.execute(f"SELECT name FROM {table} WHERE id=?", (old_id,)).fetchone()
        connection.execute(
            "INSERT OR IGNORE INTO entity_aliases VALUES (?,'name',?)", (target_id, old[0])
        )
        for affiliation in connection.execute(
            "SELECT * FROM affiliations WHERE entity_id=?", (old_id,)
        ).fetchall():
            connection.execute(
                "INSERT OR IGNORE INTO affiliations VALUES (?,?,?,?,?,?)",
                (
                    target_id,
                    affiliation["organization_id"],
                    affiliation["role"],
                    affiliation["valid_from"],
                    affiliation["valid_until"],
                    affiliation["assertion_id"],
                ),
            )
        connection.execute("DELETE FROM affiliations WHERE entity_id=?", (old_id,))
        column = "lab_id" if kind == "lab" else "researcher_id"
        for leadership in connection.execute(
            f"SELECT * FROM lab_leadership WHERE {column}=?", (old_id,)
        ).fetchall():
            lid = target_id if kind == "lab" else leadership["lab_id"]
            rid = target_id if kind == "researcher" else leadership["researcher_id"]
            if not connection.execute(
                "SELECT 1 FROM lab_leadership WHERE lab_id=? AND researcher_id=?", (lid, rid)
            ).fetchone():
                aid = assertion(
                    connection,
                    lid,
                    "leader",
                    rid,
                    excerpt=reason,
                    evidence_type="manual",
                    rule="manual-merge-v1",
                )
                connection.execute(
                    "INSERT INTO lab_leadership VALUES (?,?,?,?,?,?)",
                    (
                        lid,
                        rid,
                        leadership["role"],
                        leadership["valid_from"],
                        leadership["valid_until"],
                        aid,
                    ),
                )
        connection.execute(f"DELETE FROM lab_leadership WHERE {column}=?", (old_id,))
        connection.execute(
            "UPDATE contact_routes SET entity_id=? WHERE entity_id=?", (target_id, old_id)
        )
        connection.execute(
            "UPDATE external_identifiers SET entity_id=? WHERE entity_id=?", (target_id, old_id)
        )
        connection.execute(
            "UPDATE processing_rules SET target_entity_id=? WHERE target_entity_id=?",
            (target_id, old_id),
        )
        connection.execute(
            "UPDATE entity_redirects SET canonical_id=? WHERE canonical_id=?", (target_id, old_id)
        )
        connection.execute(
            "INSERT INTO entity_redirects VALUES (?,?,?,?)", (old_id, target_id, reason, now())
        )
        connection.execute("UPDATE entities SET review_status='excluded' WHERE id=?", (old_id,))
        connection.execute(
            "UPDATE review_items SET status='resolved',resolved_at=?,resolution=? "
            "WHERE entity_id=? AND status='open'",
            (now(), reason, old_id),
        )
        decide(
            connection,
            organization_id,
            "merge",
            entity_id=target_id,
            method="manual",
            detail={"old_id": old_id, "reason": reason},
        )
        if kind == "lab":
            from atlas.summaries import assemble_summary

            assemble_summary(connection, target_id)
    return target_id
