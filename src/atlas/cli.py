"""Command line workflows for local collection, review and export."""

import argparse
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from atlas.config import load_registry, load_vocabulary
from atlas.db import connect, dump_report, migrate, sync_registry
from atlas.export import export_verified
from atlas.pipeline import discover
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
    commands.add_parser("report", help="Database integrity, counts and run statuses")
    commands.add_parser("reviews", help="List unresolved candidate identity decisions")
    accept = commands.add_parser("accept", help="Manually confirm a candidate identity")
    accept.add_argument("candidate_id")
    accept.add_argument("--reason", required=True)
    accept.add_argument("--entity-id", help="Link to an existing entity after manual review")
    export = commands.add_parser("export", help="Atomically export verified lab identities")
    export.add_argument("--output", type=Path, default=Path("data/exports/labs.json"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if args.command == "discover" and bool(args.html) != bool(args.observed_at):
        parser.error("--html and --observed-at must be used together")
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
            print(dump_report(connection))
        elif args.command == "reviews":
            print(
                json.dumps(
                    [
                        dict(row)
                        for row in connection.execute(
                            "SELECT r.id,r.candidate_id,c.kind,c.name,c.url,r.reason "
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
                    {"labs": export_verified(connection, args.output), "output": str(args.output)}
                )
            )
        return 0
    except (ValueError, OSError) as error:
        logging.error("%s", error)
        return 1
    finally:
        connection.close()
