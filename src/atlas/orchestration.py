"""Run reviewed institution sources through the existing, separate stages."""

import tomllib

from atlas.db import report, sync_registry
from atlas.pipeline import discover
from atlas.processing import add_rule, reconcile
from atlas.profiles import enrich_profiles
from atlas.scope import organization_ids


def seed_rules(connection, path, organizations):
    if not path.exists():
        return
    with path.open("rb") as stream:
        rules = tomllib.load(stream).get("rules", [])
    for rule in rules:
        if rule["organization_id"] not in organizations:
            continue
        disabled = connection.execute(
            "SELECT 1 FROM processing_rules WHERE organization_id=? AND kind=? "
            "AND match_type=? AND match_value=? AND active=0",
            (rule["organization_id"], rule["kind"], rule["match_type"], rule["value"]),
        ).fetchone()
        if not disabled:
            add_rule(connection, **rule)


def collect(
    connection, registry, organization, cache, *, include_children=False, limit=100, rules=None
):
    # Validate selection before touching stored source definitions.
    ids = {o.id for o in registry.organizations}
    if organization not in ids:
        raise ValueError("Organization absent from selected configuration")
    sync_registry(connection, registry)
    units = organization_ids(connection, organization, include_children)
    sources = [s for s in registry.sources if s.organization_id in units]
    if not sources:
        raise ValueError("No configured sources for organization")
    if rules:
        seed_rules(connection, rules, units)
    discoveries = []
    for source in sources:
        discoveries.append({"source_id": source.id, **discover(connection, source, cache)})
    initial = [{"organization_id": unit, **reconcile(connection, unit)} for unit in sorted(units)]
    enrichments = []
    for source in sources:
        if not source.enabled or not source.access_reviewed:
            enrichments.append(
                {
                    "source_id": source.id,
                    "status": "blocked",
                    "reason": "Source disabled or access review pending",
                }
            )
            continue
        enrichments.append(
            {"source_id": source.id, **enrich_profiles(connection, source, cache, limit)}
        )
    final = [{"organization_id": unit, **reconcile(connection, unit)} for unit in sorted(units)]
    result = report(connection, organization, include_children)
    return {
        "organization_id": organization,
        "discoveries": discoveries,
        "initial_reconciliation": initial,
        "enrichments": enrichments,
        "reconciliation": final,
        "report": result,
        "status": "partial"
        if any(d["status"] != "success" for d in discoveries)
        or any(
            e.get("incomplete") or e.get("failed") or e.get("status") == "blocked"
            for e in enrichments
        )
        or any(not lab["complete"] for lab in result["lab_completeness"])
        else "success",
    }
