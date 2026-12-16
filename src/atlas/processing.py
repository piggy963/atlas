"""Deterministic identity resolution and scoped leadership, with durable human rules."""

import json
import re
import sqlite3
import unicodedata

from atlas.config import Source
from atlas.db import new_id, now
from atlas.discovery import canonical_url
from atlas.evidence import POLICY_VERSION, add_review, assertion, decide, select_field
from atlas.summaries import assemble_summary

IDENTITY_REVIEW = "Confirm identity and independent group leadership"


def source_for(connection, candidate):
    return Source.model_validate_json(
        connection.execute(
            "SELECT config_json FROM sources WHERE id=?", (candidate["source_id"],)
        ).fetchone()[0]
    )


def identity_url(candidate, source):
    payload = json.loads(candidate["payload_json"])
    if payload.get("identity_url"):
        return payload["identity_url"]
    from urllib.parse import urlsplit

    if (
        source.parser != "html_records"
        and candidate["url"]
        and urlsplit(candidate["url"]).hostname in source.allowed_hosts
    ):
        return candidate["url"]
    return None


def normalize_name(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold().strip()
    text = re.sub(r"^(professor|prof\.?|dr\.?)\s+", "", text)
    return "".join(c for c in text if c.isalnum())


def add_rule(
    connection, organization_id, kind, action, match_type, value, reason, target_entity_id=None
):
    if not reason.strip():
        raise ValueError("Review rule requires a reason")
    if action == "alias":
        entity = connection.execute(
            "SELECT kind FROM entities WHERE id=?", (target_entity_id,)
        ).fetchone()
        if not entity or entity[0] != kind:
            raise ValueError("Alias target must be an existing entity of the same kind")
    key = normalize_name(value) if match_type == "name" else canonical_url(value)
    if not key or not value.strip():
        raise ValueError("Review rule needs a nonempty match value")
    existing = connection.execute(
        "SELECT * FROM processing_rules WHERE organization_id=? AND kind=? "
        "AND match_type=? AND normalized_value=? AND active=1",
        (organization_id, kind, match_type, key),
    ).fetchone()
    if existing:
        if existing["action"] != action or existing["target_entity_id"] != target_entity_id:
            raise ValueError("Conflicting active rule; disable it explicitly before replacing")
        return existing["id"]
    rid = new_id()
    with connection:
        connection.execute(
            "INSERT INTO processing_rules VALUES (?,?,?,?,?,?,?,?,?,?,1)",
            (
                rid,
                organization_id,
                kind,
                action,
                match_type,
                value,
                key,
                target_entity_id,
                reason,
                now(),
            ),
        )
    return rid


def rules_for(connection, organization_id, kind, name, url=None):
    rules = connection.execute(
        "SELECT * FROM processing_rules WHERE organization_id=? AND kind=? AND active=1",
        (organization_id, kind),
    ).fetchall()
    return [
        r
        for r in rules
        if (r["match_type"] == "name" and r["normalized_value"] == normalize_name(name))
        or (r["match_type"] == "url" and url and r["normalized_value"] == canonical_url(url))
    ]


def resolve_reviews(connection, candidate_id, reasons):
    for reason in reasons:
        connection.execute(
            "UPDATE review_items SET status='resolved',resolved_at=?,resolution=? "
            "WHERE candidate_id=? AND reason=? AND status='open'",
            (now(), POLICY_VERSION, candidate_id, reason),
        )


def set_scope(connection, candidate_id, organization_id, state):
    connection.execute(
        "INSERT INTO processing_state VALUES (?,?,?,?,?) "
        "ON CONFLICT(candidate_id,organization_id) DO UPDATE SET "
        "scope_status=excluded.scope_status,policy_version=excluded.policy_version,updated_at=excluded.updated_at",
        (candidate_id, organization_id, state, POLICY_VERSION, now()),
    )


def mapped_entity(connection, candidate, organization_id):
    """Existing reviewed decisions win. Same URL can join records within a scope."""
    mapping = connection.execute(
        "SELECT entity_id FROM source_entity_mappings WHERE candidate_id=?",
        (candidate["id"],),
    ).fetchone()
    rules = rules_for(
        connection, organization_id, candidate["kind"], candidate["name"], candidate["url"]
    )
    targets = {r["target_entity_id"] for r in rules if r["action"] == "alias"}
    if len(targets) > 1 or (mapping and targets and mapping[0] not in targets):
        add_review(
            connection,
            candidate["id"],
            mapping[0] if mapping else None,
            "Conflicting identity rules",
        )
        return None
    if mapping:
        return mapping[0]
    target = next(iter(targets)) if targets else None
    method = "manual" if target else "automatic"
    rule = next((r for r in rules if r["action"] == "alias"), None)
    source = source_for(connection, candidate)
    authoritative_url = identity_url(candidate, source)
    if not target and authoritative_url:
        matches = connection.execute(
            "SELECT DISTINCT m.entity_id,c.* FROM source_entity_mappings m "
            "JOIN candidates c ON c.id=m.candidate_id JOIN sources s ON s.id=c.source_id "
            "WHERE c.kind=? AND (?='researcher' OR s.organization_id=?)",
            (candidate["kind"], candidate["kind"], organization_id),
        ).fetchall()
        targets = {
            r["entity_id"]
            for r in matches
            if identity_url(r, source_for(connection, r))
            and canonical_url(identity_url(r, source_for(connection, r)))
            == canonical_url(authoritative_url)
        }
        if len(targets) > 1:
            add_review(connection, candidate["id"], None, "Ambiguous official profile URL")
            return None
        target = next(iter(targets)) if targets else None
    if not target:
        possible = connection.execute(
            "SELECT DISTINCT m.entity_id,c.name FROM candidates c "
            "JOIN sources s ON s.id=c.source_id JOIN source_entity_mappings m "
            "ON m.candidate_id=c.id WHERE c.kind=? AND s.organization_id<>?",
            (candidate["kind"], organization_id),
        ).fetchall()
        if any(normalize_name(r["name"]) == normalize_name(candidate["name"]) for r in possible):
            add_review(connection, candidate["id"], None, "Possible cross-institution duplicate")
        target = new_id()
        connection.execute(
            "INSERT INTO entities VALUES (?,?,?,'verified')", (target, candidate["kind"], now())
        )
        if candidate["kind"] == "lab":
            connection.execute(
                "INSERT INTO labs(id,name) VALUES (?,?)", (target, candidate["name"])
            )
        else:
            connection.execute(
                "INSERT INTO researchers(id,name) VALUES (?,?)", (target, candidate["name"])
            )
    aid = assertion(
        connection,
        target,
        "identity_resolution",
        {"candidate_id": candidate["id"]},
        fetch_id=candidate["latest_fetch_id"],
        excerpt="Source-local directory identity",
        evidence_type="inferred",
    )
    connection.execute(
        "INSERT INTO source_entity_mappings VALUES (?,?,?)", (candidate["id"], target, aid)
    )
    decide(
        connection,
        organization_id,
        "identity",
        candidate_id=candidate["id"],
        entity_id=target,
        method=method,
        rule_id=rule["id"] if rule else None,
    )
    return target


def populate_fields(connection, candidate, entity_id):
    evidence = connection.execute(
        "SELECT * FROM assertions WHERE candidate_id=? ORDER BY observed_at,id",
        (candidate["id"],),
    ).fetchall()
    for ev in evidence:
        value = json.loads(ev["value_json"])
        if not isinstance(value, str):
            continue
        field = ev["field"]
        if candidate["kind"] == "lab":
            # Directory research titles are not asserted as actual lab names.
            field = {
                "url": "website",
                "name": "_display_label",
                "lab_name": "name",
                "research_description": "summary",
            }.get(field, field)
            supported = {"website", "research_title", "name", "summary"}
        else:
            field = {
                "url": "official_profile",
                "listed_role": "position",
                "about": "background",
                "researcher_name": "name",
            }.get(field, field)
            supported = {"official_profile", "position", "name", "background"}
        if field not in supported:
            if field == "contact_email":
                aid = assertion(
                    connection,
                    entity_id,
                    field,
                    value,
                    fetch_id=ev["fetch_id"],
                    excerpt=ev["excerpt"],
                    observed_at=ev["observed_at"],
                    rule=ev["rule_version"],
                )
                if not connection.execute(
                    "SELECT 1 FROM contact_routes WHERE entity_id=? AND kind='email' AND value=?",
                    (entity_id, value),
                ).fetchone():
                    connection.execute(
                        "INSERT INTO contact_routes VALUES (?,?,'email',?,?)",
                        (new_id(), entity_id, value, aid),
                    )
            continue
        is_profile = ev["rule_version"].startswith("profile-")
        select_field(
            connection,
            entity_id,
            field,
            value,
            fetch_id=ev["fetch_id"],
            excerpt=ev["excerpt"],
            observed_at=ev["observed_at"],
            priority=30 if is_profile else 20,
            rule=ev["rule_version"],
            candidate_id=candidate["id"],
        )
    if candidate["kind"] == "lab":
        payload = json.loads(candidate["payload_json"])
        leader = payload["fields"].get("listed_leader") or " and ".join(
            dict.fromkeys(r["name"] for r in payload.get("leaders", []) if r.get("name"))
        )
        if leader:
            select_field(
                connection,
                entity_id,
                "name",
                f"{leader} group",
                excerpt="Display label derived from listed leader; official lab name unknown",
                evidence_type="inferred",
                priority=10,
                candidate_id=candidate["id"],
            )


def affiliation(connection, entity_id, org, aid):
    if not connection.execute(
        "SELECT 1 FROM affiliations WHERE entity_id=? AND organization_id=?", (entity_id, org)
    ).fetchone():
        connection.execute(
            "INSERT INTO affiliations(entity_id,organization_id,role,assertion_id) "
            "VALUES (?,?,'member',?)",
            (entity_id, org, aid),
        )


def reconcile(connection: sqlite3.Connection, organization_id: str) -> dict:
    candidates = connection.execute(
        "SELECT c.* FROM candidates c JOIN sources s ON s.id=c.source_id "
        "WHERE s.organization_id=? ORDER BY c.kind DESC,c.id",
        (organization_id,),
    ).fetchall()
    if not connection.execute(
        "SELECT 1 FROM organizations WHERE id=?", (organization_id,)
    ).fetchone():
        raise ValueError("Unknown organization")
    counts = {"labs": 0, "researchers": 0, "leaderships": 0, "excluded": 0, "unresolved": 0}
    with connection:
        people = []
        for candidate in candidates:
            eid = mapped_entity(connection, candidate, organization_id)
            if not eid:
                continue
            populate_fields(connection, candidate, eid)
            if candidate["kind"] == "lab":
                assemble_summary(connection, eid)
            counts["labs" if candidate["kind"] == "lab" else "researchers"] += 1
            if candidate["kind"] == "researcher":
                excluded = [
                    r
                    for r in rules_for(
                        connection,
                        organization_id,
                        "researcher",
                        candidate["name"],
                        candidate["url"],
                    )
                    if r["action"] == "exclude"
                ]
                people.append((candidate, eid, excluded))
                set_scope(
                    connection,
                    candidate["id"],
                    organization_id,
                    "excluded" if excluded else "unresolved",
                )
                if excluded:
                    counts["excluded"] += 1
                    decide(
                        connection,
                        organization_id,
                        "exclude_scope",
                        candidate_id=candidate["id"],
                        entity_id=eid,
                        method="manual",
                        rule_id=excluded[0]["id"],
                        detail={"reason": excluded[0]["reason"]},
                    )
                resolve_reviews(connection, candidate["id"], [IDENTITY_REVIEW])
        for lab in (c for c in candidates if c["kind"] == "lab"):
            mapping = connection.execute(
                "SELECT entity_id FROM source_entity_mappings WHERE candidate_id=?", (lab["id"],)
            ).fetchone()
            if not mapping:
                continue
            lid = mapping[0]
            excluded = [
                r
                for r in rules_for(connection, organization_id, "lab", lab["name"], lab["url"])
                if r["action"] == "exclude"
            ]
            if excluded:
                set_scope(connection, lab["id"], organization_id, "excluded")
                decide(
                    connection,
                    organization_id,
                    "exclude_scope",
                    candidate_id=lab["id"],
                    entity_id=lid,
                    method="manual",
                    rule_id=excluded[0]["id"],
                )
                resolve_reviews(
                    connection, lab["id"], [IDENTITY_REVIEW, "Resolve listed leader identity"]
                )
                counts["excluded"] += 1
                continue
            source = source_for(connection, lab)
            if source.effective_authority not in ("lab_directory", "group_leaders"):
                set_scope(connection, lab["id"], organization_id, "unresolved")
                add_review(connection, lab["id"], lid, "Source does not establish lab membership")
                counts["unresolved"] += 1
                continue
            payload = json.loads(lab["payload_json"])
            aid = assertion(
                connection,
                lid,
                "organization_membership",
                organization_id,
                fetch_id=lab["latest_fetch_id"],
                excerpt=payload["excerpt"],
                observed_at=lab["last_seen_at"],
            )
            affiliation(connection, lid, organization_id, aid)
            set_scope(connection, lab["id"], organization_id, "included")
            resolve_reviews(connection, lab["id"], [IDENTITY_REVIEW])
            observations = connection.execute(
                "SELECT reference_json FROM leadership_observations "
                "WHERE lab_candidate_id=? AND fetch_id=? ORDER BY reference_json",
                (lab["id"], lab["latest_fetch_id"]),
            ).fetchall()
            references = [json.loads(r[0]) for r in observations]
            if not references:
                references = payload.get("leaders", []) or [
                    {"name": payload["fields"].get("listed_leader", "")}
                ]
            resolved = []
            for ref in references:
                leader = ref.get("name", "")
                alias_rules = [
                    r
                    for r in rules_for(
                        connection, organization_id, "researcher", leader, ref.get("url")
                    )
                    if r["action"] == "alias"
                ]
                targets = {r["target_entity_id"] for r in alias_rules}
                matches = []
                for person, eid, excluded in people:
                    if targets:
                        match = eid in targets
                    elif ref.get("source_key"):
                        match = (
                            person["source_id"] == lab["source_id"]
                            and person["source_key"] == ref["source_key"]
                        )
                    elif ref.get("url"):
                        official = identity_url(person, source_for(connection, person))
                        match = bool(
                            official and canonical_url(official) == canonical_url(ref["url"])
                        )
                    else:
                        match = bool(
                            leader and normalize_name(person["name"]) == normalize_name(leader)
                        )
                    if match:
                        matches.append((person, eid, excluded))
                if len({m[1] for m in matches}) != 1 or any(m[2] for m in matches):
                    add_review(connection, lab["id"], lid, "Resolve listed leader identity")
                    counts["unresolved"] += 1
                    break
                person, rid, _ = matches[0]
                resolved.append((person, rid, alias_rules, leader))
            else:
                ids = {r[1] for r in resolved}
                existing = {
                    r[0]
                    for r in connection.execute(
                        "SELECT researcher_id FROM lab_leadership "
                        "WHERE lab_id=? AND valid_until IS NULL",
                        (lid,),
                    )
                }
                if existing and existing != ids:
                    add_review(
                        connection,
                        lab["id"],
                        lid,
                        "Leadership changed; review historical relationship",
                    )
                    counts["unresolved"] += 1
                    continue
                for person, rid, alias_rules, leader in resolved:
                    evidence_id = assertion(
                        connection,
                        lid,
                        "leader",
                        rid,
                        fetch_id=lab["latest_fetch_id"],
                        excerpt=payload["excerpt"],
                        observed_at=lab["last_seen_at"],
                    )
                    if rid not in existing:
                        connection.execute(
                            "INSERT INTO lab_leadership(lab_id,researcher_id,assertion_id) "
                            "VALUES (?,?,?)",
                            (lid, rid, evidence_id),
                        )
                        existing.add(rid)
                    affiliation(connection, rid, organization_id, evidence_id)
                    set_scope(connection, person["id"], organization_id, "included")
                    decide(
                        connection,
                        organization_id,
                        "leadership",
                        candidate_id=lab["id"],
                        entity_id=lid,
                        method="manual" if alias_rules else "automatic",
                        rule_id=alias_rules[0]["id"] if alias_rules else None,
                        detail={"researcher_id": rid, "listed_leader": leader},
                    )
                resolve_reviews(
                    connection, lab["id"], [IDENTITY_REVIEW, "Resolve listed leader identity"]
                )
                counts["leaderships"] += len(ids)
    return counts
