"""Snapshot checks against temporary synthetic databases, without production data."""

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "build_demo", Path(__file__).resolve().parents[1] / "scripts/build_demo.py"
)
demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(demo)


@pytest.fixture
def demo_inputs(tmp_path):
    main = tmp_path / "main.sqlite"
    pubs = tmp_path / "pubs.sqlite"
    # Minimal source schemas make organization, authorship and scope errors visible.
    with sqlite3.connect(main) as db:
        db.executescript("""
            CREATE TABLE organizations (id,name,website);
            INSERT INTO organizations VALUES ('unit','Example Genetics','https://example.org');
            CREATE TABLE sources (id,organization_id);
            INSERT INTO sources VALUES ('s','unit'),('other','other-unit');
            CREATE TABLE candidates (id,source_id);
            INSERT INTO candidates VALUES ('c1','s'),('c2','s'),('c3','s'),('c4','other');
            CREATE TABLE source_entity_mappings (candidate_id,entity_id);
            INSERT INTO source_entity_mappings VALUES
              ('c1','lab'),('c2','pi'),('c3','affiliate'),('c4','outsider');
            CREATE TABLE processing_state (candidate_id,organization_id,scope_status);
            INSERT INTO processing_state VALUES
              ('c1','unit','included'),('c2','unit','included'),('c3','unit','excluded');
            CREATE TABLE entity_redirects (old_id);
            CREATE TABLE labs (id,name,website,active_status,summary,research_title);
            INSERT INTO labs VALUES
              ('lab','Example lab','https://example.org/lab','unknown',
               'We study cells.','Cell repair');
            CREATE TABLE researchers (id,name,official_profile,position,background);
            INSERT INTO researchers VALUES
              ('pi','Example PI','https://example.org/pi','Professor',NULL),
              ('affiliate','Affiliate PI','https://example.org/affiliate','Fellow',NULL),
              ('outsider','Other department','https://other.org',NULL,NULL);
            CREATE TABLE lab_leadership (lab_id,researcher_id,role,valid_until);
            INSERT INTO lab_leadership VALUES ('lab','pi','group_leader',NULL);
            CREATE TABLE contact_routes (entity_id,kind,value);
            CREATE TABLE external_identifiers (entity_id,scheme,value,verification_status);
            INSERT INTO external_identifiers VALUES ('pi','openalex','A1','verified');
            CREATE TABLE entity_fields (entity_id,field,priority);
            CREATE TABLE summary_passages (lab_id,position,text,method,assertion_id);
            CREATE TABLE assertions (id,fetch_id,observed_at);
            CREATE TABLE fetches (id,final_url);
        """)
    with sqlite3.connect(pubs) as db:
        db.executescript("""
            CREATE TABLE selections (researcher_id,publication_id,rank);
            INSERT INTO selections VALUES ('pi','paper',1),('affiliate','paper',1);
            CREATE TABLE publications
              (id,openalex_id,title,published_on,access_json,abstract);
            INSERT INTO publications VALUES
              ('paper','W1','Cell study','2025-01-01','{"is_oa":false}','A sourced abstract.');
            CREATE TABLE terms (namespace,id,label);
            INSERT INTO terms VALUES ('mesh','D1','Cells');
            CREATE TABLE publication_terms
              (publication_id,namespace,term_id,source,score,qualifiers_json);
            INSERT INTO publication_terms VALUES ('paper','mesh','D1','europe_pmc',NULL,'[]');
            CREATE TABLE locations (publication_id,url,kind,is_oa,license,source);
            CREATE TABLE authorships
              (publication_id,researcher_id,byline_index,author_position,
               is_corresponding,affiliations_json);
            INSERT INTO authorships VALUES
              ('paper','pi',0,'first',1,'["Example University"]'),
              ('paper','affiliate',1,'last',0,'[]');
        """)
    return main, pubs


def test_snapshot_scope_authorship_and_missing_values(demo_inputs, tmp_path):
    main, pubs = demo_inputs
    before = main.read_bytes(), pubs.read_bytes()
    data = demo.build_snapshot(main, pubs, tmp_path / "absent.csv", "unit")
    assert data["coverage"] == {
        "labs": 1,
        "researchers": 2,
        "summaries": 1,
        "leaders_with_papers": 1,
        "unique_papers": 1,
        "selected_links": 2,
    }
    people = {r["id"]: r for r in data["researchers"]}
    assert set(people) == {"pi", "affiliate"}
    assert people["pi"]["papers"] == ["paper"]
    assert people["affiliate"]["scope"] == "directory_only"
    assert data["labs"][0]["leader_ids"] == ["pi"]
    assert data["labs"][0]["contacts"] == [{"kind": "website", "value": "https://example.org/lab"}]
    paper = data["publications"][0]
    assert len(paper["authorships"]) == 2
    assert paper["terms"][0]["source"] == "europe_pmc"
    assert paper["terms"][0]["qualifiers"] == []
    assert paper["access"]["is_oa"] is False
    assert people["pi"]["identity_discovery"] is None
    json.dumps(data)
    assert (main.read_bytes(), pubs.read_bytes()) == before


def test_discovered_ids_stay_separate_from_canonical(demo_inputs, tmp_path):
    identities = tmp_path / "ids.csv"
    identities.write_text(
        "researcher_id,openalex_id,orcid,reference_status,method,source_urls\n"
        "pi,A2,0000-0001-0002-0003,match,profile_orcid,https://example.org/pi\n"
    )
    data = demo.build_snapshot(*demo_inputs, identities, "unit")
    person = next(r for r in data["researchers"] if r["id"] == "pi")
    assert person["identifiers"][0]["value"] == "A1"
    assert person["identity_discovery"]["openalex_id"] == "A2"


def test_read_only_and_unknown_organization(demo_inputs):
    with demo.read_only(demo_inputs[0]) as connection:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM labs")
    with pytest.raises(ValueError, match="Unknown organization"):
        demo.build_snapshot(*demo_inputs, organization="missing")
