"""Build a static demo snapshot without migrations, writes or network requests."""

import argparse
import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from atlas.scope import scoped_entities
from atlas.summaries import contact_options, summary_sources

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def read_only(path):
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    try:
        yield connection
    finally:
        connection.close()


def build_snapshot(
    main_path, publications_path, identity_path=None, organization="cambridge-genetics"
):
    with read_only(main_path) as main, read_only(publications_path) as pubs:
        org = main.execute(
            "SELECT name,website FROM organizations WHERE id=?", (organization,)
        ).fetchone()
        if org is None:
            raise ValueError(f"Unknown organization: {organization}")
        scoped = scoped_entities(main, {organization})
        included = scoped_entities(main, {organization}, included=True)
        redirected = {r[0] for r in main.execute("SELECT old_id FROM entity_redirects")}
        labs = [
            dict(r)
            for r in main.execute("SELECT * FROM labs ORDER BY name COLLATE NOCASE")
            if r["id"] in included and r["id"] not in redirected
        ]
        people = [
            dict(r)
            for r in main.execute("SELECT * FROM researchers ORDER BY name COLLATE NOCASE")
            if r["id"] in scoped and r["id"] not in redirected
        ]
        lab_ids, person_ids = {x["id"] for x in labs}, {x["id"] for x in people}
        links = [
            dict(r)
            for r in main.execute(
                "SELECT lab_id,researcher_id,role FROM lab_leadership WHERE valid_until IS NULL"
            )
            if r["lab_id"] in lab_ids and r["researcher_id"] in person_ids
        ]
        identities = {}
        if identity_path and identity_path.exists():
            with identity_path.open(newline="", encoding="utf-8-sig") as stream:
                identities = {r["researcher_id"]: r for r in csv.DictReader(stream)}
        selected = [
            dict(r)
            for r in pubs.execute("SELECT * FROM selections ORDER BY researcher_id,rank")
            if r["researcher_id"] in person_ids
        ]
        selected_ids = {r["publication_id"] for r in selected}
        publications = []
        for row in pubs.execute(
            "SELECT * FROM publications ORDER BY published_on DESC,openalex_id"
        ):
            if row["id"] not in selected_ids:
                continue
            paper = dict(row)
            paper["access"] = json.loads(paper.pop("access_json"))
            paper["terms"] = []
            for term in pubs.execute(
                "SELECT t.namespace,t.id,t.label,pt.source,pt.score,pt.qualifiers_json "
                "FROM publication_terms pt JOIN terms t "
                "ON t.namespace=pt.namespace AND t.id=pt.term_id "
                "WHERE pt.publication_id=? ORDER BY t.namespace,t.label,pt.source",
                (row["id"],),
            ):
                value = dict(term)
                value["qualifiers"] = json.loads(value.pop("qualifiers_json"))
                paper["terms"].append(value)
            paper["locations"] = [
                dict(r)
                for r in pubs.execute(
                    "SELECT url,kind,is_oa,license,source FROM locations WHERE publication_id=? "
                    "ORDER BY kind,url",
                    (row["id"],),
                )
            ]
            paper["authorships"] = []
            for author in pubs.execute(
                "SELECT researcher_id,byline_index,author_position,is_corresponding,"
                "affiliations_json "
                "FROM authorships WHERE publication_id=? ORDER BY byline_index,researcher_id",
                (row["id"],),
            ):
                value = dict(author)
                value["affiliations"] = json.loads(value.pop("affiliations_json"))
                paper["authorships"].append(value)
            publications.append(paper)
        for person in people:
            pid = person["id"]
            person["lab_ids"] = [r["lab_id"] for r in links if r["researcher_id"] == pid]
            person["scope"] = "lab_leader" if person["lab_ids"] else "directory_only"
            person["papers"] = [r["publication_id"] for r in selected if r["researcher_id"] == pid][
                :5
            ]
            person["contacts"] = [
                dict(r)
                for r in main.execute(
                    "SELECT DISTINCT kind,value FROM contact_routes WHERE entity_id=? "
                    "ORDER BY kind,value",
                    (pid,),
                )
            ]
            person["identifiers"] = [
                dict(r)
                for r in main.execute(
                    "SELECT scheme,value,verification_status FROM external_identifiers "
                    "WHERE entity_id=? "
                    "ORDER BY scheme",
                    (pid,),
                )
            ]
            # Read-only discovery is displayed separately from accepted canonical identifiers.
            discovery = identities.get(pid)
            person["identity_discovery"] = (
                {
                    k: discovery.get(k)
                    for k in ("openalex_id", "orcid", "reference_status", "method", "source_urls")
                }
                if discovery
                else None
            )
        for lab in labs:
            lab["leader_ids"] = [r["researcher_id"] for r in links if r["lab_id"] == lab["id"]]
            lab["contacts"] = contact_options(main, lab["id"])
            lab["summary_sources"] = summary_sources(main, lab["id"])
        return {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "organization": {"id": organization, **dict(org)},
            "labs": labs,
            "researchers": people,
            "publications": publications,
            "coverage": {
                "labs": len(labs),
                "researchers": len(people),
                "summaries": sum(bool(r["summary"]) for r in labs),
                "leaders_with_papers": sum(bool(r["papers"]) for r in people if r["lab_ids"]),
                "unique_papers": len(publications),
                "selected_links": sum(len(r["papers"]) for r in people),
            },
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data/atlas.sqlite")
    parser.add_argument("--publications-db", type=Path, default=ROOT / "data/publications.sqlite")
    parser.add_argument(
        "--identities", type=Path, default=ROOT / "data/exports/identity-refinement/identities.csv"
    )
    parser.add_argument("--organization", default="cambridge-genetics")
    parser.add_argument("--output", type=Path, default=ROOT / "web/data")
    args = parser.parse_args()
    snapshot = build_snapshot(args.db, args.publications_db, args.identities, args.organization)
    # Read all inputs before touching output; never overwrite source databases or documents.
    planning = (ROOT / "Planning.md").read_text(encoding="utf-8")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "atlas.json").write_text(
        json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
    )
    (args.output / "planning.md").write_text(planning, encoding="utf-8")
    print(json.dumps(snapshot["coverage"], indent=2))


if __name__ == "__main__":
    main()
