"""Assemble lab summaries with per-passage provenance and field completeness."""

import json

from atlas.config import Source
from atlas.descriptions import bounded, clip, duplicate
from atlas.evidence import assertion
from atlas.scope import organization_ids, scoped_entities


def assemble_summary(connection, lab_id):
    configs = [
        Source.model_validate_json(r[0])
        for r in connection.execute(
            "SELECT DISTINCT s.config_json FROM sources s JOIN candidates c ON c.source_id=s.id "
            "JOIN source_entity_mappings m ON m.candidate_id=c.id WHERE m.entity_id=?",
            (lab_id,),
        )
    ]
    aggregate_limit = min((s.crawl.aggregate_chars for s in configs), default=20000)
    previous = connection.execute(
        "SELECT a.*,ef.priority FROM entity_fields ef JOIN assertions a ON a.id=ef.assertion_id "
        "WHERE ef.entity_id=? AND ef.field='summary'",
        (lab_id,),
    ).fetchone()
    if previous and previous["priority"] >= 100:
        return
    # Persist the legacy contribution so future assemblies retain it even when
    # the first v2 crawl succeeds only on another source.
    if previous and previous["fetch_id"] and previous["rule_version"] != "summary-aggregate-v1":
        mapping = connection.execute(
            "SELECT candidate_id FROM source_entity_mappings WHERE entity_id=? LIMIT 1", (lab_id,)
        ).fetchone()
        fetch = connection.execute(
            "SELECT * FROM fetches WHERE id=?", (previous["fetch_id"],)
        ).fetchone()
        if mapping and fetch:
            connection.execute(
                "INSERT OR IGNORE INTO description_observations VALUES (?,?,?,?,?,?,?)",
                (
                    mapping[0],
                    previous["fetch_id"],
                    fetch["final_url"] or fetch["requested_url"],
                    "legacy",
                    json.dumps(bounded(json.loads(previous["value_json"]).split("\n\n"))),
                    previous["observed_at"],
                    "legacy-v1",
                ),
            )
    observations = connection.execute(
        "SELECT d.* FROM description_observations d JOIN source_entity_mappings m "
        "ON m.candidate_id=d.candidate_id WHERE m.entity_id=? AND NOT EXISTS "
        "(SELECT 1 FROM processing_decisions p WHERE p.candidate_id=d.candidate_id "
        "AND p.action='exclude_description' "
        "AND json_extract(p.detail_json,'$.fetch_id')=d.fetch_id "
        "AND json_extract(p.detail_json,'$.parser_version')=d.parser_version) "
        "ORDER BY d.observed_at,CASE WHEN d.method='legacy' THEN 0 ELSE 1 END,d.rowid",
        (lab_id,),
    ).fetchall()
    # Keep insertion order by source; newer successful passages replace that source only.
    sources = {}
    for observation in observations:
        if json.loads(observation["paragraphs_json"]):
            sources[observation["source_url"]] = observation
    if not sources:
        if previous and previous["rule_version"] == "summary-aggregate-v1":
            # Only explicit exclusions can remove all previously assembled evidence;
            # failed/empty fetches leave the older nonempty observations available.
            connection.execute("DELETE FROM summary_passages WHERE lab_id=?", (lab_id,))
            connection.execute(
                "DELETE FROM entity_fields WHERE entity_id=? AND field='summary'", (lab_id,)
            )
            connection.execute("UPDATE labs SET summary=NULL WHERE id=?", (lab_id,))
        return
    passages = []
    for source in sources.values():
        for text in json.loads(source["paragraphs_json"]):
            if duplicate(text, [p["text"] for p in passages]):
                continue
            remaining = (
                aggregate_limit
                - len("\n\n".join(p["text"] for p in passages))
                - (2 if passages else 0)
            )
            if remaining <= 0:
                break
            value = clip(text, remaining)
            if not value:
                continue
            aid = assertion(
                connection,
                lab_id,
                "summary_passage",
                value,
                fetch_id=source["fetch_id"],
                excerpt=text,
                observed_at=source["observed_at"],
                rule="description-" + source["method"],
            )
            passages.append({"text": value, "assertion_id": aid, "method": source["method"]})
    if not passages:
        return
    text = "\n\n".join(p["text"] for p in passages)
    aid = assertion(
        connection,
        lab_id,
        "summary",
        text,
        evidence_type="inferred",
        excerpt=json.dumps([p["assertion_id"] for p in passages]),
        rule="summary-aggregate-v1",
        observed_at=max(s["observed_at"] for s in sources.values()),
    )
    connection.execute("DELETE FROM summary_passages WHERE lab_id=?", (lab_id,))
    connection.executemany(
        "INSERT INTO summary_passages VALUES (?,?,?,?,?)",
        [(lab_id, i, p["text"], p["assertion_id"], p["method"]) for i, p in enumerate(passages)],
    )
    connection.execute(
        "INSERT INTO entity_fields VALUES (?,'summary',?,40) "
        "ON CONFLICT(entity_id,field) DO UPDATE SET assertion_id=excluded.assertion_id,priority=40",
        (lab_id, aid),
    )
    connection.execute("UPDATE labs SET summary=? WHERE id=?", (text, lab_id))


def summary_sources(connection, lab_id):
    selected = connection.execute(
        "SELECT priority FROM entity_fields WHERE entity_id=? AND field='summary'", (lab_id,)
    ).fetchone()
    if selected and selected[0] >= 100:
        return []
    return [
        dict(row)
        for row in connection.execute(
            "SELECT p.position,p.text,p.method,p.assertion_id,"
            "f.final_url AS source_url,a.observed_at "
            "FROM summary_passages p JOIN assertions a ON a.id=p.assertion_id "
            "LEFT JOIN fetches f ON f.id=a.fetch_id WHERE p.lab_id=? ORDER BY p.position",
            (lab_id,),
        )
    ]


def contact_options(connection, lab_id):
    emails = [
        dict(r)
        for r in connection.execute(
            "SELECT DISTINCT kind,value FROM contact_routes WHERE kind='email' AND "
            "(entity_id=? OR entity_id IN (SELECT researcher_id FROM lab_leadership "
            "WHERE lab_id=? AND valid_until IS NULL)) ORDER BY value",
            (lab_id, lab_id),
        )
    ]
    if emails:
        return emails
    lab = connection.execute("SELECT website FROM labs WHERE id=?", (lab_id,)).fetchone()
    return [{"kind": "website", "value": lab[0]}] if lab and lab[0] else []


def completeness(connection, organization=None, include_children=False):
    results = []
    selected = (
        scoped_entities(connection, organization_ids(connection, organization, include_children))
        if organization
        else None
    )
    for lab in connection.execute(
        "SELECT l.* FROM labs l WHERE NOT EXISTS "
        "(SELECT 1 FROM entity_redirects r WHERE r.old_id=l.id) ORDER BY l.name"
    ):
        if selected is not None and lab["id"] not in selected:
            continue
        reasons = []
        if not (lab["summary"] or "").strip():
            reasons.append("missing_summary")
            for check in connection.execute(
                "SELECT e.reasons_json FROM lab_enrichment_checks e "
                "JOIN source_entity_mappings m ON m.candidate_id=e.candidate_id "
                "WHERE m.entity_id=?",
                (lab["id"],),
            ):
                reasons.extend(json.loads(check[0]))
        if not (lab["research_title"] or "").strip():
            reasons.append("missing_title")
        results.append(
            {
                "id": lab["id"],
                "name": lab["name"],
                "complete": not reasons,
                "fallback_assisted": any(
                    s["method"] == "fallback" for s in summary_sources(connection, lab["id"])
                ),
                "reasons": list(dict.fromkeys(reasons)),
            }
        )
    return results
