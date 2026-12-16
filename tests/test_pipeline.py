import json
import sqlite3

import httpx
import pytest

from atlas.db import migrate, report
from atlas.discovery import parse_directory
from atlas.export import export_verified
from atlas.fetch import AccessBlocked, Fetcher, Page
from atlas.pipeline import discover
from atlas.review import accept_candidate

CAPTURE = "2026-12-01T12:00:00+00:00"


def test_table_headers_in_ordinary_cells_are_not_labs(lab_source, fixtures):
    result = parse_directory((fixtures / "labs.html").read_text(), lab_source, lab_source.url)
    assert result.rows_seen == len(result.candidates) == 2
    assert "Research Title" not in {record.name for record in result.candidates}


def replay(connection, source, tmp_path, fixtures, name="labs.html", captured=CAPTURE):
    return discover(connection, source, tmp_path / "cache", fixtures / name, captured)


def test_migration_idempotent_and_foreign_keys_enforced(connection):
    migrate(connection)
    assert connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 4
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("INSERT INTO labs(id,name) VALUES ('missing','Invalid')")
    connection.rollback()
    assert report(connection)["integrity"] == "ok"
    assert report(connection)["foreign_key_errors"] == []


def test_replay_is_idempotent_and_preserves_evidence(connection, lab_source, tmp_path, fixtures):
    first = replay(connection, lab_source, tmp_path, fixtures)
    original = [dict(row) for row in connection.execute("SELECT * FROM candidates ORDER BY id")]
    second = replay(
        connection, lab_source, tmp_path, fixtures, captured="2026-12-02T12:00:00+00:00"
    )
    assert first["status"] == second["status"] == "success"
    assert first["candidates"] == second["candidates"] == 2
    current = [dict(row) for row in connection.execute("SELECT * FROM candidates ORDER BY id")]
    assert [row["id"] for row in current] == [row["id"] for row in original]
    assert all(row["first_seen_at"] == CAPTURE for row in current)
    assert connection.execute("SELECT COUNT(*) FROM candidate_observations").fetchone()[0] == 4
    assert connection.execute("SELECT COUNT(*) FROM labs").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM review_items").fetchone()[0] == 2
    assert (
        connection.execute(
            "SELECT last_success_at FROM sources WHERE id=?", (lab_source.id,)
        ).fetchone()[0]
        is None
    )


def test_pi_discovery_does_not_assume_lab_leadership(connection, pi_source, tmp_path, fixtures):
    result = replay(connection, pi_source, tmp_path, fixtures, "pis.html")
    assert result["status"] == "success"
    assert {row[0] for row in connection.execute("SELECT name FROM candidates")} == {
        "Ada Example",
        "Ben Example",
    }
    assert connection.execute("SELECT COUNT(*) FROM lab_leadership").fetchone()[0] == 0


def test_partial_replay_reports_unread_pages(connection, pi_source, tmp_path, fixtures):
    result = replay(connection, pi_source, tmp_path, fixtures, "pis-next.html")
    assert result["status"] == "partial"
    assert result["candidates"] == 1
    assert "next page" in result["issues"][0]


def test_failed_parse_preserves_candidates_and_retains_fetch(
    connection, lab_source, tmp_path, fixtures
):
    replay(connection, lab_source, tmp_path, fixtures)
    empty = tmp_path / "empty.html"
    empty.write_text("<main>Page unavailable</main>")
    result = discover(connection, lab_source, tmp_path / "cache", empty, CAPTURE)
    assert result["status"] == "failed"
    assert connection.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 2
    assert connection.execute("SELECT COUNT(*) FROM fetches").fetchone()[0] == 2


def test_older_replay_cannot_overwrite_newer_payload(connection, lab_source, tmp_path, fixtures):
    replay(connection, lab_source, tmp_path, fixtures)
    changed = tmp_path / "older.html"
    changed.write_text((fixtures / "labs.html").read_text().replace("Chromatin Group", "Old Name"))
    discover(connection, lab_source, tmp_path / "cache", changed, "2026-11-01T12:00:00+00:00")
    row = connection.execute("SELECT * FROM candidates WHERE url IS NOT NULL").fetchone()
    assert row["name"] == "Chromatin Group"
    assert row["first_seen_at"] == "2026-11-01T12:00:00+00:00"
    assert row["last_seen_at"] == CAPTURE


def test_manual_review_export_and_repeated_collection(connection, lab_source, tmp_path, fixtures):
    replay(connection, lab_source, tmp_path, fixtures)
    candidate_id = connection.execute("SELECT id FROM candidates WHERE url IS NOT NULL").fetchone()[
        0
    ]
    output = tmp_path / "public.json"
    assert export_verified(connection, output) == 0
    entity_id = accept_candidate(connection, candidate_id, "Official group page checked")
    assert accept_candidate(connection, candidate_id, "Already checked") == entity_id
    assert export_verified(connection, output) == 1
    content = output.read_text()
    assert json.loads(content)["labs"][0]["active_status"] == "unknown"
    assert "Official group page checked" not in content
    assert "cache_path" not in content
    assert "listed_leader" not in content
    replay(connection, lab_source, tmp_path, fixtures)
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM review_items WHERE candidate_id=? AND status='open'",
            (candidate_id,),
        ).fetchone()[0]
        == 0
    )
    assert connection.execute("SELECT COUNT(*) FROM lab_leadership").fetchone()[0] == 0


def test_changed_identity_can_be_reaffirmed_without_overwriting_canonical(
    connection, lab_source, tmp_path, fixtures
):
    replay(connection, lab_source, tmp_path, fixtures)
    candidate_id = connection.execute("SELECT id FROM candidates WHERE url IS NOT NULL").fetchone()[
        0
    ]
    entity_id = accept_candidate(connection, candidate_id, "Checked group identity")
    changed = tmp_path / "changed.html"
    changed.write_text((fixtures / "labs.html").read_text().replace("Chromatin Group", "New Title"))
    discover(connection, lab_source, tmp_path / "cache", changed, "2026-12-02T12:00:00+00:00")
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM review_items WHERE candidate_id=? AND status='open'",
            (candidate_id,),
        ).fetchone()[0]
        == 1
    )
    assert (
        accept_candidate(connection, candidate_id, "Same group, changed research title")
        == entity_id
    )
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM review_items WHERE candidate_id=? AND status='open'",
            (candidate_id,),
        ).fetchone()[0]
        == 0
    )
    assert (
        connection.execute("SELECT name FROM labs WHERE id=?", (entity_id,)).fetchone()[0]
        == "Chromatin Group"
    )


def test_can_map_duplicate_candidate_to_existing_entity(connection, lab_source, tmp_path, fixtures):
    replay(connection, lab_source, tmp_path, fixtures)
    ids = [r[0] for r in connection.execute("SELECT id FROM candidates")]
    entity_id = accept_candidate(connection, ids[0], "Reviewed identity")
    assert accept_candidate(connection, ids[1], "Manually confirmed alias", entity_id) == entity_id
    assert connection.execute("SELECT COUNT(*) FROM labs").fetchone()[0] == 1


def test_live_access_gate_and_host_allowlist(connection, lab_source, tmp_path):
    result = discover(connection, lab_source, tmp_path / "cache")
    assert result["status"] == "blocked"
    with Fetcher(lab_source, tmp_path / "cache") as fetcher:
        with pytest.raises(AccessBlocked):
            fetcher.check_url("https://other.example/people")
        with pytest.raises(AccessBlocked):
            fetcher.check_url("http://www.gen.cam.ac.uk/people")


def test_pagination_loop_is_partial_and_preserves_observations(
    connection, pi_source, tmp_path, monkeypatch
):
    source = pi_source.model_copy(update={"access_reviewed": True})
    html = (
        '<main><a data-testid="card-person" href="/p/a">'
        '<p data-testid="card-name">Ada</p></a><a rel="next" href="'
        + source.url
        + '">Next</a></main>'
    )
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: Page(url, url, CAPTURE, 200, "hash", "fixture.html", "text/html", html),
    )
    result = discover(connection, source, tmp_path / "cache")
    assert result["status"] == "partial"
    assert any("loop" in issue for issue in result["issues"])


def test_robots_disallow_prevents_directory_fetch(lab_source, tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.fetch.time.sleep", lambda seconds: None)
    requested = []

    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(200, text="User-agent: *\nDisallow: /research/\n")

    with Fetcher(lab_source, tmp_path / "cache") as fetcher:
        fetcher.client.close()
        fetcher.client = httpx.Client(transport=httpx.MockTransport(handler))
        with pytest.raises(AccessBlocked, match="disallows"):
            fetcher.fetch(lab_source.url)
    assert len(requested) == 1
    assert requested[0].endswith("/robots.txt")


def test_live_pagination_success(connection, pi_source, tmp_path, monkeypatch):
    source = pi_source.model_copy(update={"access_reviewed": True})

    def fetch(self, url):
        second = "page=1" in url
        html = (
            '<main><a data-testid="card-person" href="/p/'
            + ("b" if second else "a")
            + '"><p data-testid="card-name">'
            + ("Ben" if second else "Ada")
            + "</p></a>"
            + ("" if second else '<a rel="next" href="?page=1">Next</a>')
            + "</main>"
        )
        return Page(url, url, CAPTURE, 200, "hash", "fixture.html", "text/html", html)

    monkeypatch.setattr(Fetcher, "fetch", fetch)
    result = discover(connection, source, tmp_path / "cache")
    assert result["status"] == "success"
    assert result["pages"] == result["candidates"] == 2
    assert connection.execute(
        "SELECT last_success_at FROM sources WHERE id=?", (source.id,)
    ).fetchone()[0]


def test_transaction_rolls_back_candidate_batch(
    connection, lab_source, tmp_path, fixtures, monkeypatch
):
    import atlas.pipeline as pipeline

    original = pipeline.ingest

    def broken(connection, source, record, fetch_id, observed_at):
        original(connection, source, record, fetch_id, observed_at)
        raise RuntimeError("Simulated interruption")

    monkeypatch.setattr(pipeline, "ingest", broken)
    with pytest.raises(RuntimeError):
        replay(connection, lab_source, tmp_path, fixtures)
    assert connection.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] == 0
    assert connection.execute("SELECT status FROM collection_runs").fetchone()[0] == "failed"
    assert connection.execute("SELECT COUNT(*) FROM fetches").fetchone()[0] == 1
