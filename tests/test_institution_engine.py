import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from atlas.cli import main
from atlas.config import Organization, Registry, Source, load_registry
from atlas.db import connect, migrate, report, sync_registry
from atlas.descriptions import extract_description, relevant_links
from atlas.discovery import parse_directory
from atlas.evaluation import evaluate_reference
from atlas.export import export_verified
from atlas.fetch import AccessBlocked, Fetcher, Page
from atlas.orchestration import collect
from atlas.pipeline import discover
from atlas.processing import add_rule, reconcile
from atlas.profiles import enrich_profiles

CAPTURE = "2026-12-16T05:18:00+00:00"
ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/institutions"


def source_for(org="unit-a", identifier="groups", authority="group_leaders", **changes):
    records = [
        {
            "kind": "researcher",
            "label_field": "researcher_name",
            "url_field": "official_profile",
            "identity_url_field": "official_profile",
            "fields": {
                "researcher_name": {"selector": ".pi", "required": True},
                "official_profile": {"selector": ".profile", "attribute": "href", "required": True},
            },
        }
    ]
    if authority in ("group_leaders", "lab_directory"):
        records.insert(
            0,
            {
                "kind": "lab",
                "label_field": "lab_name",
                "url_field": "website",
                "key_field": "lab_name",
                "fields": {
                    "lab_name": {"selector": ".lab", "required": True},
                    "website": {"selector": ".profile", "attribute": "href"},
                    "research_title": {"selector": ".topic"},
                    "leader_names": {"selector": ".pi", "multiple": True},
                    "leader_urls": {"selector": ".profile", "attribute": "href", "multiple": True},
                },
            },
        )
    data = dict(
        id=identifier,
        organization_id=org,
        kind="labs" if len(records) > 1 else "pis",
        url="https://institute.example/groups",
        parser="html_records",
        authority=authority,
        allowed_hosts=["institute.example"],
        allowed_paths=["/groups"],
        row_selector=".record",
        records=records,
        enabled=True,
        access_reviewed=True,
        access_notes="Test reviewed source",
    )
    data.update(changes)
    return Source.model_validate(data)


@pytest.fixture
def generic(tmp_path):
    organizations = [
        Organization(id="university", name="Example University", kind="university"),
        Organization(id="unit-a", name="Unit A", kind="department", parent_id="university"),
        Organization(id="unit-b", name="Unit B", kind="institute"),
    ]
    registry = Registry(version=2, organizations=organizations, sources=[source_for()])
    connection = connect(tmp_path / "generic.sqlite")
    migrate(connection)
    sync_registry(connection, registry)
    yield connection, registry
    connection.close()


def html(name="Ada Example", lab="Example Lab", url="/people/ada", topic="DNA repair"):
    return (
        f'<div class="record"><a class="profile" href="{url}">'
        f'<b class="pi">{name}</b></a><span class="lab">{lab}</span>'
        f'<span class="topic">{topic}</span></div>'
    )


def replay(connection, source, tmp_path, text):
    path = tmp_path / "directory.html"
    path.write_text(text)
    return discover(connection, source, tmp_path / "cache", path, CAPTURE)


@pytest.mark.parametrize("wrapper", ["div", "li", "tr"])
def test_layout_independent_explicit_fields_and_mixed_records(wrapper):
    source = source_for()
    page = html().replace("<div", "<" + wrapper).replace("</div>", "</" + wrapper + ">")
    if wrapper == "tr":
        page = page.replace('<b class="pi">', '<td class="pi">').replace("</b>", "</td>")
    parsed = parse_directory(page, source, source.url)
    assert len(parsed.candidates) == 2
    lab, person = parsed.candidates
    assert lab.fields["lab_name"] == "Example Lab"
    assert lab.fields["research_title"] == "DNA repair"
    assert lab.source_key != person.source_key
    assert lab.url == person.url
    assert lab.leaders[-1].source_key == person.source_key


def test_membership_and_relationship_provenance_and_repeat(generic, tmp_path):
    connection, registry = generic
    result = replay(connection, registry.sources[0], tmp_path, html())
    assert result["status"] == "success"
    assert reconcile(connection, "unit-a")["leaderships"] == 1
    assert tuple(connection.execute("SELECT name,research_title FROM labs").fetchone()) == (
        "Example Lab",
        "DNA repair",
    )
    assert connection.execute("SELECT count(*) FROM leadership_observations").fetchone()[0] >= 1
    decision_count = connection.execute("SELECT count(*) FROM processing_decisions").fetchone()[0]
    reconcile(connection, "unit-a")
    assert (
        connection.execute("SELECT count(*) FROM processing_decisions").fetchone()[0]
        == decision_count
    )
    assert (
        connection.execute("SELECT count(*) FROM decision_configurations").fetchone()[0]
        == decision_count
    )
    assert connection.execute("SELECT count(*) FROM configuration_snapshots").fetchone()[0] >= 1


def test_plain_people_and_affiliates_never_create_labs(generic, tmp_path):
    connection, registry = generic
    for authority in ("people", "affiliates"):
        source = source_for(identifier=authority, authority=authority)
        sync_registry(
            connection, Registry(version=2, organizations=registry.organizations, sources=[source])
        )
        replay(connection, source, tmp_path, html())
    reconcile(connection, "unit-a")
    assert connection.execute("SELECT count(*) FROM labs").fetchone()[0] == 0
    assert connection.execute("SELECT count(*) FROM lab_leadership").fetchone()[0] == 0
    with pytest.raises(ValidationError, match="authoritative"):
        source_for(authority="people", records=source_for().model_dump()["records"])


def test_multiple_leaders_and_shared_lab_website_do_not_merge(generic, tmp_path):
    connection, registry = generic
    people = source_for(identifier="people", authority="people")
    lab = source_for(identifier="labs", authority="lab_directory")
    lab = lab.model_copy(update={"records": [lab.records[0]]})
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[people, lab])
    )
    replay(connection, people, tmp_path, html() + html("Bob Example", "Other Lab", "/people/bob"))
    co = (
        '<div class="record"><span class="lab">Joint Lab</span>'
        '<a class="profile" href="/people/ada"><b class="pi">Ada Example</b></a>'
        '<a class="profile" href="/people/bob"><b class="pi">Bob Example</b></a>'
        '<span class="topic">DNA</span></div>'
    )
    replay(connection, lab, tmp_path, co + html("Ada Example", "Separate Lab", "/people/ada"))
    result = reconcile(connection, "unit-a")
    assert result["leaderships"] == 3
    assert connection.execute("SELECT count(*) FROM labs").fetchone()[0] == 2


def test_global_researcher_identity_requires_authoritative_url(generic, tmp_path):
    connection, registry = generic
    one = source_for(authority="people")
    two = source_for(org="unit-b", identifier="other", authority="people")
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[one, two])
    )
    replay(connection, one, tmp_path, html())
    reconcile(connection, "unit-a")
    replay(connection, two, tmp_path, html())
    reconcile(connection, "unit-b")
    assert connection.execute("SELECT count(*) FROM researchers").fetchone()[0] == 1
    replay(connection, two, tmp_path, html(url="/people/different"))
    reconcile(connection, "unit-b")
    assert connection.execute("SELECT count(*) FROM researchers").fetchone()[0] == 2
    assert (
        connection.execute(
            "SELECT count(*) FROM review_items WHERE reason='Possible cross-institution duplicate'"
        ).fetchone()[0]
        >= 1
    )


def test_scope_exclusion_and_report_export_selection(generic, tmp_path):
    connection, registry = generic
    two = source_for(org="unit-b", identifier="other")
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[two])
    )
    replay(connection, registry.sources[0], tmp_path, html())
    reconcile(connection, "unit-a")
    replay(connection, two, tmp_path, html("Bob Example", "Other Lab", "/people/bob"))
    reconcile(connection, "unit-b")
    add_rule(connection, "unit-b", "lab", "exclude", "name", "Example Lab", "Only this unit")
    assert report(connection, "unit-a")["counts"]["labs"] == 1
    assert report(connection, "unit-b")["counts"]["labs"] == 1
    assert report(connection, "university", True)["counts"]["labs"] == 1
    output = tmp_path / "export.json"
    assert export_verified(connection, output, "unit-a") == 1
    assert json.loads(output.read_text())["labs"][0]["name"] == "Example Lab"


def test_title_is_not_lab_name_and_profile_mapping_populates_it(generic, tmp_path, monkeypatch):
    connection, registry = generic
    source = registry.sources[0].model_copy(deep=True)
    source.profile.field_mappings["research_title"] = __import__(
        "atlas.config", fromlist=["FieldMapping"]
    ).FieldMapping(selector=".scientific-title")
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[source])
    )
    replay(connection, source, tmp_path, html(topic=""))
    reconcile(connection, "unit-a")

    def page(self, url):
        return Page(
            url,
            url,
            CAPTURE,
            200,
            "hash",
            "cache.html",
            "text/html",
            "<main><header><h1>Ada Example</h1></header>"
            '<p class="scientific-title">DNA repair mechanisms</p>'
            "<h2>Research</h2><p>We study DNA repair in cells.</p></main>",
        )

    monkeypatch.setattr(Fetcher, "fetch", page)
    assert enrich_profiles(connection, source, tmp_path / "cache")["complete"] == 1
    reconcile(connection, "unit-a")
    assert (
        connection.execute("SELECT research_title FROM labs").fetchone()[0]
        == "DNA repair mechanisms"
    )
    assert report(connection, "unit-a")["lab_completeness"][0]["complete"]


def test_domain_independent_page_roles():
    html = (
        '<nav><a href="/research">Research</a></nav><main><h1>Example Lab</h1>'
        '<a href="https://dedicated.example/">Personal Group Site</a></main>'
    )
    from atlas.config import ProfileConfig

    profile = ProfileConfig(lab_link_selector='a:-soup-contains("Personal Group Site")')
    for host in ("www.cam.ac.uk", "another-university.edu", "institute.example"):
        links = relevant_links(html, "https://" + host, role="institutional_group", profile=profile)
        assert links == [(0, "https://dedicated.example/", True)]
        assert (
            len(relevant_links(html, "https://" + host, role="lab_website", profile=profile)) == 2
        )


def test_shared_institutional_page_needs_identity():
    html = (
        "<main><h1>Research</h1><h2>Research</h2><p>Our lab studies unrelated science.</p></main>"
    )
    assert extract_description(html, identities=["Ada Example"])[0] == []


def test_config_and_inspection_never_create_database(tmp_path, capsys):
    path = tmp_path / "absent" / "database.sqlite"
    config = ROOT / "config/institutions.toml"
    assert main(["--config", str(config), "--db", str(path), "config", "validate"]) == 0
    capsys.readouterr()
    assert not path.parent.exists()
    assert (
        main(
            [
                "--config",
                str(config),
                "--db",
                str(path),
                "source",
                "inspect",
                "--source",
                "mrc-lmb-leaders",
                "--html",
                str(FIXTURES / "lmb-directory.html"),
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["rows_seen"] == result["accepted_rows"] == 54
    assert not path.parent.exists()


def test_real_directory_row_accounting():
    registry = load_registry(ROOT / "config/institutions.toml")
    expected = [("biochemistry", 40, 37, 3), ("lmb", 54, 54, 0)]
    for source, (name, total, accepted, excluded) in zip(
        registry.sources[-2:], expected, strict=True
    ):
        parsed = parse_directory(
            (FIXTURES / (name + "-directory.html")).read_text(), source, source.url
        )
        assert (parsed.rows_seen, parsed.accepted_rows, parsed.excluded_rows) == (
            total,
            accepted,
            excluded,
        )
        assert parsed.rejected_rows == 0 and not parsed.issues
        assert len(parsed.candidates) == accepted * 2
        assert len({c.source_key for c in parsed.candidates}) == accepted * 2


def test_twenty_reviewed_profiles_match_manual_research_expectations():
    registry = load_registry(ROOT / "config/institutions.toml")
    expected = [
        "life first emerged from chemistry",
        "codon usage",
        "polysaccharide",
        "virulence proteins",
        "cancer",
        "DNA damage response",
        "Orientia tsutsugamushi",
        "environmental stress",
        "disordered proteins",
        "animal cells control their size",
        "nuclear",
        "protein folding",
        "Neuronal circuits",
        "survive challenges",
        "learned behaviours",
        "phagocytes",
        "molecular machines",
        "Embryo development",
        "RNA polymerase II",
        "alternative splicing",
    ]
    from atlas.profiles import parse_profile

    entries = json.loads((FIXTURES / "sources.json").read_text())
    assert len(entries) == len(expected) == 20
    for entry, phrase in zip(entries, expected, strict=True):
        source = registry.sources[-2 if entry["site"] == "biochemistry" else -1]
        data = (FIXTURES / entry["fixture"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["fixture_sha256"]
        html = data.decode()
        paragraphs, method = extract_description(
            html, identities=[entry["name"]], profile=source.profile, crawl=source.crawl
        )
        assert method == "explicit" and 1 <= len(paragraphs) <= 3
        text = " ".join(paragraphs)
        assert phrase.casefold() in text.casefold(), entry["name"]
        assert (
            "tragic death" not in text
            and "was on a train" not in text
            and "will join the LMB" not in text
        )
        fields = parse_profile(
            html, "lab", entry["name"], profile=source.profile, base_url=entry["url"]
        )
        assert fields["research_title"][0]
        assert fields["research_title"][0] != entry["name"]


def test_static_pages_pagination_path_limits_and_unsupported(generic, tmp_path, monkeypatch):
    connection, registry = generic
    source = source_for(pages=["https://institute.example/groups/second"])
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[source])
    )
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: Page(
            url,
            url,
            CAPTURE,
            200,
            "h",
            "c",
            "text/html",
            html("Ada" if not url.endswith("second") else "Bob", url=url),
        ),
    )
    assert discover(connection, source, tmp_path / "cache")["pages"] == 2
    with Fetcher(source, tmp_path / "cache") as fetcher:
        with pytest.raises(AccessBlocked, match="paths"):
            fetcher.check_url("https://institute.example/unrelated")
    empty = replay(connection, source, tmp_path, "<main><script>loadRecords()</script></main>")
    assert empty["status"] == "failed"
    assert "Unsupported layout" in empty["issues"][0]


def test_orchestration_and_reference(generic, tmp_path, monkeypatch):
    connection, registry = generic

    def fetch(self, url):
        text = (
            html()
            if url.endswith("/groups")
            else (
                "<main><h1>Example Lab</h1><h2>Research</h2>"
                "<p>We study DNA repair in human cells.</p></main>"
            )
        )
        return Page(url, url, CAPTURE, 200, "hash", "cached.html", "text/html", text)

    monkeypatch.setattr(Fetcher, "fetch", fetch)
    result = collect(connection, registry, "unit-a", tmp_path / "cache")
    assert result["status"] == "success"
    assert result["report"]["counts"]["lab_leadership"] == 1
    reference = {
        "organization_id": "unit-a",
        "labs": [
            {
                "name": "Example Lab",
                "url": "https://institute.example/people/ada",
                "fields": {"research_title": "DNA repair", "summary": "DNA repair"},
                "contains": ["summary"],
            }
        ],
    }
    assert evaluate_reference(connection, reference)["pass"]
    reference["labs"][0]["fields"]["summary"] = "This was never said"
    assert not evaluate_reference(connection, reference)["pass"]


def test_exclusion_in_one_unit_preserves_shared_researcher_elsewhere(generic, tmp_path):
    connection, registry = generic
    first = registry.sources[0]
    second = source_for(org="unit-b", identifier="second")
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[second])
    )
    replay(connection, first, tmp_path, html())
    reconcile(connection, "unit-a")
    add_rule(connection, "unit-b", "researcher", "exclude", "name", "Ada Example", "Reviewed scope")
    replay(connection, second, tmp_path, html())
    reconcile(connection, "unit-b")
    assert connection.execute("SELECT count(*) FROM researchers").fetchone()[0] == 1
    assert report(connection, "unit-a")["counts"]["lab_leadership"] == 1
    person = connection.execute("SELECT id FROM researchers").fetchone()[0]
    units = {
        r[0]
        for r in connection.execute(
            "SELECT organization_id FROM affiliations WHERE entity_id=?", (person,)
        )
    }
    assert units == {"unit-a"}
    assert report(connection, "unit-b")["unresolved_relationships"]


def test_missing_field_on_half_of_paired_row_is_reported(generic, tmp_path):
    connection, registry = generic
    source = registry.sources[0].model_copy(deep=True)
    source.records[1].fields["researcher_name"].selector = ".missing"
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[source])
    )
    result = replay(connection, source, tmp_path, html())
    assert result["status"] == "partial"
    assert "mapping problems" in result["issues"][0]


def test_evaluation_cli_is_read_only(generic, tmp_path, capsys):
    connection, registry = generic
    replay(connection, registry.sources[0], tmp_path, html())
    reconcile(connection, "unit-a")
    db = tmp_path / "generic.sqlite"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    path = tmp_path / "reference.json"
    path.write_text(
        json.dumps(
            {
                "organization_id": "unit-a",
                "labs": [{"name": "Example Lab", "fields": {"research_title": "DNA repair"}}],
            }
        )
    )
    assert main(["--db", str(db), "evaluate", "--reference", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["pass"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_validation_rejects_bad_include_and_selectors_without_database(tmp_path, capsys):
    bad = tmp_path / "bad.toml"
    child = tmp_path / "child.toml"
    bad.write_text("version=2\ninclude=['child.toml']\n")
    child.write_text("version=2\nsurprise='typo'\n")
    db = tmp_path / "absent.sqlite"
    assert main(["--config", str(bad), "--db", str(db), "config", "validate"]) == 1
    assert not db.exists()
    child.write_text("version=2\ninclude=['bad.toml']\n")
    assert main(["--config", str(bad), "--db", str(db), "config", "validate"]) == 1
    assert not db.exists()
    with pytest.raises(ValueError):
        source_for(row_selector="[invalid")


def test_leader_roster_infers_one_display_label_without_inventing_topic(generic, tmp_path):
    from atlas.config import FieldMapping

    connection, registry = generic
    source = registry.sources[0].model_copy(deep=True)
    record = source.records[0]
    record.fields["researcher_name"] = FieldMapping(selector=".pi")
    record.fields["lab_name"].required = False
    record.label_field = record.key_field = "researcher_name"
    source = Source.model_validate(source.model_dump())
    sync_registry(
        connection, Registry(version=2, organizations=registry.organizations, sources=[source])
    )
    replay(connection, source, tmp_path, html(lab="", topic=""))
    assert reconcile(connection, "unit-a")["leaderships"] == 1
    lab = connection.execute("SELECT name,research_title FROM labs").fetchone()
    assert lab["name"] == "Ada Example group" and lab["research_title"] is None
