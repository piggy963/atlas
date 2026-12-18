"""Command line workflows for local collection, review and export."""

import argparse
import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from atlas.config import load_registry, load_vocabulary
from atlas.db import connect, dump_report, migrate, sync_registry
from atlas.discovery import parse_directory
from atlas.evidence import override_field
from atlas.export import export_verified
from atlas.merge import merge_entities
from atlas.orchestration import collect, seed_rules
from atlas.pipeline import discover
from atlas.processing import add_rule, reconcile
from atlas.profiles import enrich_profiles
from atlas.review import accept_candidate


def capture_time(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use an ISO 8601 capture timestamp") from error
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("Capture timestamp needs a timezone")
    if parsed > datetime.now(UTC):
        raise argparse.ArgumentTypeError("Capture timestamp cannot be in the future")
    return parsed.astimezone(UTC).isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/atlas.sqlite"))
    parser.add_argument("--config", type=Path, default=Path("config/sources.toml"))
    commands = parser.add_subparsers(dest="command", required=True)
    from atlas.publications.cli import add_parser as add_publications_parser

    add_publications_parser(commands)
    init = commands.add_parser(
        "init", help="Apply migrations and register source and vocabulary configs"
    )
    init.add_argument("--vocabulary", type=Path, default=Path("config/vocabulary.toml"))
    collection = commands.add_parser("discover", help="Collect lab or PI candidates")
    collection.add_argument("kind", choices=["labs", "pis"])
    collection.add_argument("--source", required=True)
    collection.add_argument("--html", type=Path, help="Replay a saved UTF-8 directory page")
    collection.add_argument("--observed-at", type=capture_time, help="Original page capture time")
    collection.add_argument("--cache", type=Path, default=Path("data/cache"))
    report_parser = commands.add_parser(
        "report", help="Database integrity, counts and run statuses"
    )
    report_parser.add_argument("--organization")
    report_parser.add_argument("--include-children", action="store_true")
    config_parser = commands.add_parser(
        "config", help="Validate configuration without opening a database"
    )
    config_parser.add_argument("operation", choices=["validate"])
    source_parser = commands.add_parser(
        "source", help="Inspect a directory without opening a database"
    )
    source_parser.add_argument("operation", choices=["inspect"])
    source_parser.add_argument("--source", required=True)
    source_parser.add_argument("--html", type=Path, required=True)
    source_parser.add_argument("--page-url")
    evaluation = commands.add_parser(
        "evaluate", help="Compare an independent JSON reference read-only"
    )
    evaluation.add_argument("--reference", type=Path, required=True)
    run_parser = commands.add_parser(
        "collect", help="Collect and reconcile configured institution sources"
    )
    run_parser.add_argument("--organization", required=True)
    run_parser.add_argument("--include-children", action="store_true")
    run_parser.add_argument("--limit", type=int, default=100)
    run_parser.add_argument("--cache", type=Path, default=Path("data/cache"))
    run_parser.add_argument("--rules", type=Path, default=Path("config/review_rules.toml"))
    commands.add_parser("reviews", help="List unresolved candidate identity decisions")
    accept = commands.add_parser("accept", help="Manually confirm a candidate identity")
    accept.add_argument("candidate_id")
    accept.add_argument("--reason", required=True)
    accept.add_argument("--entity-id", help="Link to an existing entity after manual review")
    export = commands.add_parser("export", help="Atomically export verified lab identities")
    export.add_argument("--output", type=Path, default=Path("data/exports/labs.json"))
    export.add_argument("--organization")
    export.add_argument("--include-children", action="store_true")
    process = commands.add_parser(
        "reconcile", help="Resolve identities, fields and department leadership"
    )
    process.add_argument("--organization", required=True)
    process.add_argument("--rules", type=Path, default=Path("config/review_rules.toml"))
    enrich = commands.add_parser("enrich", help="Collect a bounded set of official profiles")
    enrich.add_argument("--source", required=True)
    enrich.add_argument("--limit", type=int, default=10)
    enrich.add_argument("--cache", type=Path, default=Path("data/cache"))
    enrich.add_argument("--candidate", help="Recheck one lab candidate within the selected source")
    rules = commands.add_parser("rules", help="List persistent manual rules")
    rules.add_argument("--organization", required=True)
    rule = commands.add_parser("rule-add", help="Remember a scoped alias or exclusion")
    rule.add_argument("--organization", required=True)
    rule.add_argument("--kind", choices=["lab", "researcher"], required=True)
    rule.add_argument("--action", choices=["alias", "exclude"], required=True)
    rule.add_argument("--match-type", choices=["name", "url"], default="name")
    rule.add_argument("--value", required=True)
    rule.add_argument("--target-entity")
    rule.add_argument("--reason", required=True)
    disable = commands.add_parser(
        "rule-disable", help="Disable a rule without deleting its history"
    )
    disable.add_argument("rule_id")
    field = commands.add_parser("field-set", help="Persist a manual field correction")
    field.add_argument("--entity", required=True)
    field.add_argument("--field", required=True)
    field.add_argument("--value", required=True)
    field.add_argument("--reason", required=True)
    merge = commands.add_parser("merge", help="Merge manually confirmed duplicate identities")
    merge.add_argument("--from-id", required=True)
    merge.add_argument("--into-id", required=True)
    merge.add_argument("--organization", required=True)
    merge.add_argument("--reason", required=True)
    entities = commands.add_parser("entities", help="Find canonical IDs and their scope")
    entities.add_argument("--organization", required=True)
    entities.add_argument("--kind", choices=["lab", "researcher"])
    entities.add_argument("--name", default="")
    details = commands.add_parser("details", help="Inspect selected fields and their evidence")
    details.add_argument("entity_id")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.command == "publications":
        from atlas.publications.cli import run as run_publications

        return run_publications(args)
    if args.command == "discover" and bool(args.html) != bool(args.observed_at):
        parser.error("--html and --observed-at must be used together")
    if args.command == "evaluate":
        from atlas.evaluation import evaluate_reference

        try:
            database = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
            database.row_factory = sqlite3.Row
            database.execute("PRAGMA query_only=ON")
            try:
                result = evaluate_reference(database, json.loads(args.reference.read_text()))
                print(json.dumps(result, indent=2))
                return 0 if result["pass"] else 2
            finally:
                database.close()
        except (ValueError, OSError, sqlite3.Error, KeyError) as error:
            logging.error("%s", error)
            return 1
    if args.command in ("config", "source"):
        try:
            registry = load_registry(args.config)
            if args.command == "config":
                print(
                    json.dumps(
                        {
                            "valid": True,
                            "version": registry.version,
                            "organizations": [o.id for o in registry.organizations],
                            "sources": [s.id for s in registry.sources],
                        },
                        indent=2,
                    )
                )
                return 0
            source = next((s for s in registry.sources if s.id == args.source), None)
            if source is None:
                raise ValueError("Unknown source")
            result = parse_directory(args.html.read_text(), source, args.page_url or source.url)
            if not result.rows_seen:
                result.issues.append(
                    {"reason": "No static rows: check selector or unsupported JavaScript layout"}
                )
            print(result.model_dump_json(indent=2))
            return 0 if result.candidates and not result.rejected_rows and not result.issues else 2
        except (ValueError, OSError) as error:
            logging.error("%s", error)
            return 1
    connection = connect(args.db)
    try:
        migrate(connection)
        if args.command == "init":
            registry = load_registry(args.config)
            vocabulary = load_vocabulary(args.vocabulary)
            sync_registry(connection, registry)
            with connection:
                for term in vocabulary.terms:
                    connection.execute(
                        "INSERT INTO terms(id,label,facet,ontology_uri) VALUES (?,?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET label=excluded.label,facet=excluded.facet,"
                        "ontology_uri=excluded.ontology_uri",
                        (term.id, term.label, term.facet, term.ontology_uri),
                    )
                for term in vocabulary.terms:
                    connection.execute(
                        "UPDATE terms SET parent_id=? WHERE id=?", (term.parent_id, term.id)
                    )
                    for alias in term.aliases:
                        connection.execute(
                            "INSERT OR IGNORE INTO term_aliases(term_id,alias) VALUES (?,?)",
                            (term.id, alias),
                        )
            print(dump_report(connection))
        elif args.command == "discover":
            registry = load_registry(args.config)
            source = next((s for s in registry.sources if s.id == args.source), None)
            if not source or source.kind != args.kind:
                raise ValueError("Unknown source or source kind does not match the command")
            sync_registry(connection, registry)
            result = discover(connection, source, args.cache, args.html, args.observed_at)
            print(json.dumps(result, indent=2))
            return 0 if result["status"] == "success" else 2
        elif args.command == "report":
            print(dump_report(connection, args.organization, args.include_children))
        elif args.command == "collect":
            result = collect(
                connection,
                load_registry(args.config),
                args.organization,
                args.cache,
                include_children=args.include_children,
                limit=args.limit,
                rules=args.rules,
            )
            print(json.dumps(result, indent=2))
            return 0 if result["status"] == "success" else 2
        elif args.command == "reviews":
            print(
                json.dumps(
                    [
                        dict(row)
                        for row in connection.execute(
                            "SELECT r.id,r.candidate_id,r.entity_id,c.kind,c.name,c.url,r.reason "
                            "FROM review_items r "
                            "LEFT JOIN candidates c ON c.id=r.candidate_id WHERE r.status='open' "
                            "ORDER BY r.created_at"
                        )
                    ],
                    indent=2,
                )
            )
        elif args.command == "accept":
            print(accept_candidate(connection, args.candidate_id, args.reason, args.entity_id))
        elif args.command == "export":
            print(
                json.dumps(
                    {
                        "labs": export_verified(
                            connection, args.output, args.organization, args.include_children
                        ),
                        "output": str(args.output),
                    }
                )
            )
        elif args.command == "reconcile":
            seed_rules(connection, args.rules, {args.organization})
            print(json.dumps(reconcile(connection, args.organization), indent=2))
        elif args.command == "enrich":
            registry = load_registry(args.config)
            source = next((s for s in registry.sources if s.id == args.source), None)
            if source is None:
                raise ValueError("Unknown source")
            sync_registry(connection, registry)
            result = enrich_profiles(
                connection, source, args.cache, args.limit, candidate_id=args.candidate
            )
            print(json.dumps(result, indent=2))
            return 2 if result["failed"] or result.get("incomplete") else 0
        elif args.command == "rules":
            print(
                json.dumps(
                    [
                        dict(r)
                        for r in connection.execute(
                            "SELECT * FROM processing_rules WHERE organization_id=?",
                            (args.organization,),
                        )
                    ],
                    indent=2,
                )
            )
        elif args.command == "rule-add":
            print(
                add_rule(
                    connection,
                    args.organization,
                    args.kind,
                    args.action,
                    args.match_type,
                    args.value,
                    args.reason,
                    args.target_entity,
                )
            )
        elif args.command == "rule-disable":
            with connection:
                changed = connection.execute(
                    "UPDATE processing_rules SET active=0 WHERE id=?", (args.rule_id,)
                ).rowcount
                if not changed:
                    raise ValueError("Unknown rule")
        elif args.command == "field-set":
            override_field(connection, args.entity, args.field, args.value, args.reason)
        elif args.command == "merge":
            print(
                merge_entities(
                    connection, args.from_id, args.into_id, args.organization, args.reason
                )
            )
        elif args.command == "entities":
            rows = connection.execute(
                "SELECT DISTINCT e.id,e.kind,e.review_status,COALESCE(l.name,r.name) AS name,"
                "p.scope_status FROM entities e JOIN source_entity_mappings m ON m.entity_id=e.id "
                "JOIN candidates c ON c.id=m.candidate_id JOIN sources s ON s.id=c.source_id "
                "LEFT JOIN labs l ON l.id=e.id LEFT JOIN researchers r ON r.id=e.id "
                "LEFT JOIN processing_state p ON p.candidate_id=c.id "
                "AND p.organization_id=s.organization_id "
                "WHERE s.organization_id=? AND (? IS NULL OR e.kind=?) "
                "AND COALESCE(l.name,r.name) LIKE ? ORDER BY name",
                (args.organization, args.kind, args.kind, "%" + args.name + "%"),
            )
            print(json.dumps([dict(row) for row in rows], indent=2))
        elif args.command == "details":
            from atlas.summaries import contact_options, summary_sources

            rows = connection.execute(
                "SELECT ef.field,a.value_json,a.evidence_type,a.rule_version,a.observed_at,"
                "f.final_url AS source_url,ef.priority FROM entity_fields ef "
                "JOIN assertions a ON a.id=ef.assertion_id LEFT JOIN fetches f ON f.id=a.fetch_id "
                "WHERE ef.entity_id=? ORDER BY ef.field",
                (args.entity_id,),
            )
            print(
                json.dumps(
                    {
                        "fields": [dict(row) for row in rows],
                        "summary_passages": summary_sources(connection, args.entity_id),
                        "contacts": contact_options(connection, args.entity_id),
                    },
                    indent=2,
                )
            )
        return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        logging.error("%s", error)
        return 1
    finally:
        connection.close()
