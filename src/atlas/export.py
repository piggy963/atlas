"""Minimal public projection: verified identities and source links only."""

import json
import os
import sqlite3
import tempfile
from pathlib import Path

from atlas.db import now
from atlas.scope import organization_ids, scoped_entities
from atlas.summaries import contact_options, summary_sources


def export_verified(
    connection: sqlite3.Connection, output: Path, organization=None, include_children=False
) -> int:
    records = []
    selected = (
        scoped_entities(
            connection, organization_ids(connection, organization, include_children), included=True
        )
        if organization
        else None
    )
    for lab in connection.execute(
        "SELECT l.* FROM labs l JOIN entities e ON e.id=l.id "
        "WHERE e.review_status='verified' AND NOT EXISTS "
        "(SELECT 1 FROM entity_redirects r WHERE r.old_id=l.id) "
        "AND (NOT EXISTS (SELECT 1 FROM source_entity_mappings m JOIN processing_state p "
        "ON p.candidate_id=m.candidate_id WHERE m.entity_id=l.id) "
        "OR EXISTS (SELECT 1 FROM source_entity_mappings m JOIN processing_state p "
        "ON p.candidate_id=m.candidate_id WHERE m.entity_id=l.id AND p.scope_status='included')) "
        "ORDER BY l.id"
    ):
        if selected is not None and lab["id"] not in selected:
            continue
        evidence = [
            dict(row)
            for row in connection.execute(
                "SELECT a.field,f.final_url AS source_url,a.observed_at "
                "FROM assertions a JOIN fetches f ON f.id=a.fetch_id "
                "WHERE a.entity_id=? AND a.review_status='verified' AND a.evidence_type='source' "
                "AND (a.field<>'summary_passage' OR EXISTS "
                "(SELECT 1 FROM summary_passages p "
                "WHERE p.assertion_id=a.id AND p.lab_id=a.entity_id)) "
                "ORDER BY a.field,a.observed_at",
                (lab["id"],),
            )
        ]
        records.append(
            {
                "id": lab["id"],
                "name": lab["name"],
                "website": lab["website"],
                "active_status": lab["active_status"],
                "research_title": lab["research_title"],
                "summary": lab["summary"],
                "summary_passages": summary_sources(connection, lab["id"]),
                "contacts": contact_options(connection, lab["id"]),
                "field_evidence": [
                    dict(row)
                    for row in connection.execute(
                        "SELECT ef.field,a.evidence_type,a.rule_version,a.observed_at,"
                        "f.final_url AS source_url FROM entity_fields ef JOIN assertions a "
                        "ON a.id=ef.assertion_id LEFT JOIN fetches f ON f.id=a.fetch_id "
                        "WHERE ef.entity_id=? ORDER BY ef.field",
                        (lab["id"],),
                    )
                ],
                "sources": evidence,
            }
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=output.parent, prefix=".atlas-export-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(
                {"schema_version": 1, "generated_at": now(), "labs": records}, stream, indent=2
            )
            stream.write("\n")
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return len(records)
