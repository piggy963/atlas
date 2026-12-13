import pytest

from atlas.db import new_id, now
from atlas.evidence import override_field, select_field
from atlas.export import export_verified
from atlas.fetch import Fetcher, Page
from atlas.merge import merge_entities
from atlas.pipeline import discover
from atlas.processing import add_rule, reconcile
from atlas.profiles import enrich_profiles, parse_profile

ORG = "cambridge-genetics"
CAPTURE = "2026-12-01T12:00:00+00:00"


def seed(connection, source, cache, path, text):
    path.write_text(text)
    return discover(connection, source, cache, path, CAPTURE)


def people(*names):
    return (
        "<main>"
        + "".join(
            f'<a data-testid="card-person" href="/people/{i}">'
            f'<p data-testid="card-name">{name}</p>'
            '<ul data-testid="card-roles">Research Fellow</ul></a>'
            for i, name in enumerate(names)
        )
        + "</main>"
    )


def labs(*names):
    return (
        "<main><table>"
        + "".join(
            f'<tr><td>{name}</td><td><a href="/groups/{i}">Research topic {i}</a></td></tr>'
            for i, name in enumerate(names)
        )
        + "</table></main>"
    )


def collect_pair(
    connection, lab_source, pi_source, tmp_path, leader="Ada Example", person="Ada Example"
):
    seed(connection, lab_source, tmp_path / "cache", tmp_path / "labs.html", labs(leader))
    seed(connection, pi_source, tmp_path / "cache", tmp_path / "people.html", people(person))


def test_reconcile_separates_research_title_and_links_unique_leader(
    connection, lab_source, pi_source, tmp_path
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    result = reconcile(connection, ORG)
    assert result["leaderships"] == 1
    lab = connection.execute("SELECT * FROM labs").fetchone()
    assert lab["name"] == "Ada Example group"
    assert lab["research_title"] == "Research topic 0"
    person = connection.execute("SELECT * FROM researchers").fetchone()
    assert person["position"] == "Research Fellow"
    assert connection.execute("SELECT COUNT(*) FROM affiliations").fetchone()[0] == 2
    before = {
        t: connection.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("labs", "researchers", "lab_leadership", "processing_decisions", "assertions")
    }
    reconcile(connection, ORG)
    assert before == {
        t: connection.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in before
    }
    assert (
        connection.execute("SELECT COUNT(*) FROM review_items WHERE status='open'").fetchone()[0]
        == 0
    )


def test_reviewed_alias_survives_repeated_collection_and_resolves_queue(
    connection, lab_source, pi_source, tmp_path
):
    collect_pair(connection, lab_source, pi_source, tmp_path, "Ash Example", "Ashraf Example")
    assert reconcile(connection, ORG)["unresolved"] == 1
    rid = connection.execute("SELECT id FROM researchers").fetchone()[0]
    add_rule(
        connection, ORG, "researcher", "alias", "name", "Ash Example", "Reviewed same person", rid
    )
    assert reconcile(connection, ORG)["leaderships"] == 1
    collect_pair(connection, lab_source, pi_source, tmp_path, "Ash Example", "Ashraf Example")
    changed = tmp_path / "updated-labs.html"
    changed.write_text(labs("Ash Example").replace("Research topic 0", "Updated research title"))
    discover(connection, lab_source, tmp_path / "cache", changed, "2026-12-02T12:00:00+00:00")
    reconcile(connection, ORG)
    assert connection.execute("SELECT COUNT(*) FROM researchers").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM lab_leadership").fetchone()[0] == 1
    assert (
        connection.execute("SELECT COUNT(*) FROM review_items WHERE status='open'").fetchone()[0]
        == 0
    )


def test_scope_exclusion_preserves_person_without_department_affiliation(
    connection, lab_source, pi_source, tmp_path
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    seed(
        connection,
        pi_source,
        tmp_path / "cache",
        tmp_path / "people.html",
        people("Ada Example", "External Person"),
    )
    add_rule(
        connection, ORG, "researcher", "exclude", "name", "External Person", "Affiliated elsewhere"
    )
    result = reconcile(connection, ORG)
    assert result["excluded"] == 1 and result["leaderships"] == 1
    external = connection.execute(
        "SELECT id FROM researchers WHERE name='External Person'"
    ).fetchone()[0]
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM affiliations WHERE entity_id=?", (external,)
        ).fetchone()[0]
        == 0
    )
    assert connection.execute("SELECT COUNT(*) FROM labs").fetchone()[0] == 1


def test_same_names_are_ambiguous_and_not_merged(connection, lab_source, pi_source, tmp_path):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    seed(
        connection,
        pi_source,
        tmp_path / "cache",
        tmp_path / "people.html",
        people("Ada Example", "Ada Example"),
    )
    result = reconcile(connection, ORG)
    assert result["unresolved"] == 1
    assert connection.execute("SELECT COUNT(*) FROM researchers").fetchone()[0] == 2
    assert connection.execute("SELECT COUNT(*) FROM lab_leadership").fetchone()[0] == 0


def test_alias_is_scoped_and_conflicting_rules_fail(connection, lab_source, pi_source, tmp_path):
    collect_pair(connection, lab_source, pi_source, tmp_path, "Ash Example", "Ashraf Example")
    reconcile(connection, ORG)
    rid = connection.execute("SELECT id FROM researchers").fetchone()[0]
    add_rule(
        connection, "mrc-lmb", "researcher", "alias", "name", "Ash Example", "Other unit only", rid
    )
    assert reconcile(connection, ORG)["unresolved"] == 1
    add_rule(connection, ORG, "researcher", "alias", "name", "Ash Example", "Reviewed", rid)
    with pytest.raises(ValueError, match="Conflicting"):
        add_rule(connection, ORG, "researcher", "exclude", "name", "Ash Example", "Conflicts")


def test_manual_field_override_survives_processing(connection, lab_source, pi_source, tmp_path):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    reconcile(connection, ORG)
    lid = connection.execute("SELECT id FROM labs").fetchone()[0]
    override_field(connection, lid, "name", "Verified Official Lab", "PI confirmed name")
    reconcile(connection, ORG)
    assert (
        connection.execute("SELECT name FROM labs WHERE id=?", (lid,)).fetchone()[0]
        == "Verified Official Lab"
    )
    with pytest.raises(ValueError):
        override_field(connection, lid, "unrecognised_field", "value", "bad field")
    assert (
        connection.execute("SELECT name FROM labs WHERE id=?", (lid,)).fetchone()[0]
        == "Verified Official Lab"
    )


def test_source_conflict_is_queued_and_profile_priority_wins(
    connection, lab_source, pi_source, tmp_path
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    reconcile(connection, ORG)
    lab = connection.execute("SELECT * FROM candidates WHERE kind='lab'").fetchone()
    lid = connection.execute("SELECT id FROM labs").fetchone()[0]
    fid = lab["latest_fetch_id"]
    with connection:
        select_field(
            connection,
            lid,
            "summary",
            "First account",
            fetch_id=fid,
            excerpt="First account",
            priority=20,
        )
        run = connection.execute("SELECT run_id FROM fetches WHERE id=?", (fid,)).fetchone()[0]
        other = new_id()
        connection.execute(
            "INSERT INTO fetches(id,run_id,requested_url,observed_at,acquisition) "
            "VALUES (?,?,?,?,'replay')",
            (other, run, "https://other.example/profile", now()),
        )
        assert not select_field(
            connection,
            lid,
            "summary",
            "Conflicting account",
            fetch_id=other,
            excerpt="Conflicting account",
            priority=20,
            candidate_id=lab["id"],
        )
        assert select_field(
            connection,
            lid,
            "summary",
            "Profile account",
            fetch_id=fid,
            excerpt="Profile account",
            priority=30,
        )
    assert connection.execute("SELECT summary FROM labs").fetchone()[0] == "Profile account"
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM review_items WHERE reason LIKE 'Conflicting%'"
        ).fetchone()[0]
        == 1
    )


def test_profile_evidence_excludes_navigation_and_preserves_quote():
    html = (
        "<nav>Email: wrong@example.org</nav><main><h1>Example Group</h1>"
        "<h2>Research Interests</h2><p>We study DNA repair.</p>"
        "<h2>Contact</h2><p>Email: ada at example.org</p></main>"
    )
    facts = parse_profile(html, "lab", "Research topic")
    assert facts["lab_name"][0] == "Example Group"
    assert "DNA repair" in facts["research_description"][0]
    assert facts["contact_email"] == ("ada@example.org", "Email: ada at example.org")


def test_profile_identity_mismatch_and_multiple_mailboxes():
    with pytest.raises(ValueError, match="identity"):
        parse_profile("<main><h1>Someone Else</h1></main>", "researcher", "Ada Example")
    facts = parse_profile(
        '<main><h1>Dr Ada Example</h1><a href="mailto:a@example.org">A</a>'
        '<a href="mailto:b@example.org">B</a></main>',
        "researcher",
        "Ada Example",
    )
    assert "contact_email" not in facts


def test_excluded_lab_is_not_exported_and_field_evidence_is_explicit(
    connection, lab_source, pi_source, tmp_path
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    reconcile(connection, ORG)
    output = tmp_path / "public.json"
    assert export_verified(connection, output) == 1
    import json

    record = json.loads(output.read_text())["labs"][0]
    assert record["research_title"] == "Research topic 0"
    assert any(
        field["field"] == "name" and field["evidence_type"] == "inferred"
        for field in record["field_evidence"]
    )
    assert "excerpt" not in output.read_text()
    add_rule(
        connection, ORG, "lab", "exclude", "name", "Research topic 0", "Reviewed outside scope"
    )
    reconcile(connection, ORG)
    assert export_verified(connection, output) == 0


def test_new_leader_does_not_silently_overwrite_relationship(
    connection, lab_source, pi_source, tmp_path
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    reconcile(connection, ORG)
    seed(
        connection,
        pi_source,
        tmp_path / "cache",
        tmp_path / "people.html",
        people("Ada Example", "Ben Example"),
    )
    seed(connection, lab_source, tmp_path / "cache", tmp_path / "labs.html", labs("Ben Example"))
    reconcile(connection, ORG)
    assert connection.execute("SELECT COUNT(*) FROM lab_leadership").fetchone()[0] == 1
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM review_items WHERE reason LIKE 'Leadership changed%'"
        ).fetchone()[0]
        == 1
    )


def test_manual_merge_redirects_duplicate_and_keeps_future_imports_linked(
    connection, lab_source, pi_source, tmp_path
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    seed(
        connection,
        pi_source,
        tmp_path / "cache",
        tmp_path / "people.html",
        people("Ada Example", "Ada Example"),
    )
    reconcile(connection, ORG)
    ids = [r[0] for r in connection.execute("SELECT id FROM researchers ORDER BY id")]
    merge_entities(connection, ids[0], ids[1], ORG, "Reviewed duplicate official profiles")
    assert reconcile(connection, ORG)["leaderships"] == 1
    assert (
        connection.execute(
            "SELECT COUNT(DISTINCT entity_id) FROM source_entity_mappings WHERE entity_id IN (?,?)",
            ids,
        ).fetchone()[0]
        == 1
    )
    assert (
        connection.execute(
            "SELECT canonical_id FROM entity_redirects WHERE old_id=?", (ids[0],)
        ).fetchone()[0]
        == ids[1]
    )
    assert merge_entities(connection, ids[0], ids[1], ORG, "Repeat decision") == ids[1]


def test_profile_collection_populates_fields_and_records_failed_profile(
    connection, lab_source, pi_source, tmp_path, monkeypatch
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    source = lab_source.model_copy(update={"access_reviewed": True})
    html = (
        "<main><h1>Official Example Group</h1><h2>Research Interests</h2>"
        "<p>We study DNA repair.</p><h2>Contact</h2><p>Email: ada at example.org</p></main>"
    )
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: Page(url, url, CAPTURE, 200, "hash", "cached.html", "text/html", html),
    )
    assert enrich_profiles(connection, source, tmp_path / "cache")["processed"] == 1
    reconcile(connection, ORG)
    lab = connection.execute("SELECT * FROM labs").fetchone()
    assert lab["name"] == "Official Example Group"
    assert "DNA repair" in lab["summary"]
    assert connection.execute("SELECT value FROM contact_routes").fetchone()[0] == "ada@example.org"
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: Page(
            url, url, CAPTURE, 404, "hash", "cached.html", "text/html", "Not found"
        ),
    )
    assert enrich_profiles(connection, source, tmp_path / "cache")["failed"] == 1
    assert connection.execute("SELECT name FROM labs").fetchone()[0] == "Official Example Group"
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM review_items WHERE reason='Profile extraction failed' "
            "AND status='open'"
        ).fetchone()[0]
        == 1
    )
