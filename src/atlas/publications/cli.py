"""CLI boundary: publication operations never migrate the Atlas database."""

import json
import logging
import sqlite3
from pathlib import Path

from atlas.publications import collection, identity, storage
from atlas.publications.extraction import author_id, orcid
from atlas.publications.http import CachedHTTP, Settings, Unavailable


def add_parser(commands):
    parser = commands.add_parser(
        "publications", help="Independent publication database and author identity workflows"
    )
    parser.add_argument(
        "operation",
        choices=[
            "inspect-identities",
            "resolve-identities",
            "collect",
            "report",
            "export",
            "reviews",
            "identity-review",
            "benchmark",
        ],
    )
    parser.add_argument("--publications-db", type=Path, default=Path("data/publications.sqlite"))
    parser.add_argument("--settings", type=Path, default=Path("config/publications.toml"))
    parser.add_argument("--cache-dir", type=Path, help="Override the publication response cache")
    parser.add_argument("--organization")
    parser.add_argument("--researcher")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Revalidate cached requests; failures retain previous data",
    )
    parser.add_argument(
        "--benchmark",
        type=Path,
        help="Independent Genetics reference workbook, read after discovery",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review-id", type=int)
    parser.add_argument("--author", help="Reviewed OpenAlex author ID")
    parser.add_argument("--orcid")
    parser.add_argument("--reason")


def report(db, people):
    ids = {p["id"] for p in people}
    refs = [
        dict(r)
        for r in db.execute(
            "SELECT id,name,openalex_id,orcid,identity_status,benchmark_status "
            "FROM researcher_refs ORDER BY name"
        )
        if r["id"] in ids
    ]
    selected = {
        r["researcher_id"]: r["n"]
        for r in db.execute(
            "SELECT researcher_id,count(*) AS n FROM selections GROUP BY researcher_id"
        )
    }
    for r in refs:
        r["selected"] = selected.get(r["id"], 0)
    links = [dict(r) for r in db.execute("SELECT * FROM selections") if r["researcher_id"] in ids]
    publications = {r["publication_id"] for r in links}
    attempted_works = {
        r["work_id"]
        for r in db.execute("SELECT researcher_id,work_id FROM attempts")
        if r["researcher_id"] in ids and r["work_id"]
    }
    reviews = [
        dict(r)
        for r in db.execute("SELECT * FROM reviews WHERE status='open'")
        if r["researcher_id"] in ids or r["publication_id"] in publications | attempted_works
    ]
    return {
        "researchers": refs,
        "current_authorship_selections": len(links),
        "current_unique_publications": len(publications),
        "open_reviews": reviews,
        "integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
        "foreign_key_errors": [tuple(r) for r in db.execute("PRAGMA foreign_key_check")],
        "latest_run": dict(row)
        if (row := db.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone())
        else None,
    }


def export(db, people):
    result = report(db, people)
    ids = {p["id"] for p in people}
    rows = []
    for row in db.execute("SELECT * FROM current_publications ORDER BY researcher_id,rank"):
        if row["researcher_id"] not in ids:
            continue
        p = dict(row)
        p["access"] = json.loads(p.pop("access_json"))
        p["terms"] = [
            {
                **dict(t),
                "qualifiers": json.loads(t["qualifiers_json"]),
                "attributes": json.loads(t["attributes_json"]),
            }
            for t in db.execute(
                "SELECT pt.*,t.label FROM publication_terms pt JOIN terms t ON "
                "t.namespace=pt.namespace AND t.id=pt.term_id WHERE publication_id=?",
                (p["id"],),
            )
        ]
        p["locations"] = [
            dict(location)
            for location in db.execute("SELECT * FROM locations WHERE publication_id=?", (p["id"],))
        ]
        p["authorships"] = [
            dict(a)
            for a in db.execute("SELECT * FROM authorships WHERE publication_id=?", (p["id"],))
        ]
        p["abstract_evidence"] = [
            dict(a)
            for a in db.execute(
                "SELECT * FROM abstract_observations WHERE work_id=?", (p["openalex_id"],)
            )
        ]
        rows.append(p)
    return {**result, "publications": rows}


def run(args):
    main = None
    db = None
    http = None
    run_id = None
    try:
        settings = Settings.load(args.settings)
        if args.cache_dir:
            settings.cache_dir = str(args.cache_dir)
        write = args.operation in ("resolve-identities", "identity-review")
        main = sqlite3.connect(
            args.db.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True
        )
        main.row_factory = sqlite3.Row
        main.execute("PRAGMA foreign_keys=ON")
        if not write:
            main.execute("PRAGMA query_only=ON")
        if args.operation == "inspect-identities":
            db = None
        elif args.operation in ("report", "export", "reviews"):
            db = sqlite3.connect(args.publications_db.resolve().as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
        else:
            db = storage.connect(args.publications_db)
        people = storage.researchers(
            main,
            args.organization,
            args.researcher,
            leaders=args.operation
            not in (
                "inspect-identities",
                "resolve-identities",
                "identity-review",
                "benchmark",
                "reviews",
            ),
        )
        if args.limit is not None:
            if args.limit < 1:
                raise ValueError("--limit must be positive")
            people = people[: args.limit]
        if args.operation == "inspect-identities":
            http = CachedHTTP(settings, offline=args.offline, refresh=args.refresh)
            rows = identity.inspect_identities(main, http, people)
            result = {
                "identities": rows,
                "read_only": True,
                "cache": http.stats,
                "status": "success"
                if all(r["status"] == "identified" for r in rows)
                else "partial",
            }
            if args.benchmark:
                result["benchmark"] = identity.compare_inspection(main, rows, args.benchmark)
                if not result["benchmark"]["pass"]:
                    result["status"] = "partial"
        elif args.operation in ("report", "export", "reviews"):
            result = export(db, people) if args.operation == "export" else report(db, people)
            if args.operation == "reviews":
                result = result["open_reviews"]
        else:
            storage.sync_refs(db, main, args.db, people)
            run_id = storage.begin_run(
                db,
                args.operation,
                {
                    "settings": settings.__dict__,
                    "organization": args.organization,
                    "researcher": args.researcher,
                    "offline": args.offline,
                    "refresh": args.refresh,
                },
            )
            http = CachedHTTP(settings, offline=args.offline, refresh=args.refresh)
            if args.operation == "resolve-identities":
                rows = identity.resolve(main, db, http, people)
                result = {"identities": rows}
                if args.benchmark:
                    result["benchmark"] = identity.benchmark(main, db, args.benchmark)
                identity.persist_identifiers(main, db)
                result["status"] = (
                    "success"
                    if all(r["status"] in ("verified", "manual") for r in rows)
                    and result.get("benchmark", {}).get("pass", True)
                    else "partial"
                )
            elif args.operation == "benchmark":
                if not args.benchmark:
                    raise ValueError("--benchmark workbook is required")
                result = identity.benchmark(main, db, args.benchmark)
                result["status"] = "success" if result["pass"] else "partial"
            elif args.operation == "identity-review":
                if not args.review_id or not args.author or not args.reason:
                    raise ValueError("identity-review requires --review-id, --author and --reason")
                item = db.execute(
                    "SELECT * FROM reviews WHERE id=? AND status='open'", (args.review_id,)
                ).fetchone()
                if not item or not item["researcher_id"]:
                    raise ValueError("Unknown open identity review")
                person = next((p for p in people if p["id"] == item["researcher_id"]), None)
                if not person:
                    raise ValueError("Reviewed researcher is outside requested scope")
                aid = author_id(args.author)
                if not aid:
                    raise ValueError("Invalid OpenAlex author ID")
                author, doc = http.api("authors/" + aid, days=settings.author_days)
                oid = orcid(args.orcid) if args.orcid else orcid(author.get("orcid"))
                if args.orcid and not oid:
                    raise ValueError("Invalid ORCID")
                evidence = {
                    "reason": args.reason,
                    "review_id": args.review_id,
                    "author": aid,
                    **doc.evidence(),
                }
                if not identity.accept_identity(main, db, person, aid, oid, evidence, manual=True):
                    raise ValueError(
                        "Review conflicts with an existing verified mapping; resolve that "
                        "mapping first"
                    )
                with db:
                    db.execute(
                        "UPDATE researcher_refs SET benchmark_status='manual' WHERE id=?",
                        (person["id"],),
                    )
                    db.execute(
                        "UPDATE reviews SET status='resolved',resolution=? WHERE "
                        "researcher_id=? AND status='open'",
                        (args.reason, person["id"]),
                    )
                identity.observation(db, person["id"], aid, "manual", evidence)
                identity.persist_identifiers(main, db)
                result = {"status": "success", "researcher_id": person["id"], "openalex_id": aid}
            else:
                rows = collection.collect(db, http, people, run_id)
                result = {
                    "status": "success"
                    if all(r["status"] == "complete" for r in rows)
                    else "partial",
                    "researchers": rows,
                }
            result["cache"] = http.stats
            storage.finish_run(db, run_id, result)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False))
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 2 if isinstance(result, dict) and result.get("status") == "partial" else 0
    except (ValueError, TypeError, OSError, sqlite3.Error, Unavailable, KeyError) as error:
        if db and run_id:
            storage.finish_run(db, run_id, {"status": "failed", "error": str(error)})
        logging.error("%s", error)
        return 1
    finally:
        if http:
            http.close()
        if db:
            db.close()
        if main:
            main.close()
