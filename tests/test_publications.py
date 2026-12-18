import hashlib
import json

import httpx
import pytest

from atlas.db import new_id, now
from atlas.publications import collection, identity, storage
from atlas.publications.extraction import (
    clean_abstract,
    html_abstract,
    identifiers,
    inverted_abstract,
)
from atlas.publications.http import CachedHTTP, Cooldown, Document, Settings, Unavailable

TEXT = (
    "We investigate how cells coordinate gene expression during development using quantitative "
    "experiments and computational models. Our results identify a regulatory mechanism that "
    "connects chromatin organization with tissue specific transcription and changes in cell fate."
)


def inverted(text=TEXT):
    result = {}
    for i, word in enumerate(text.split()):
        result.setdefault(word, []).append(i)
    return result


def work(i=1, **updates):
    return {
        "id": f"https://openalex.org/W{i}",
        "title": f"Cell regulation study {i}",
        "doi": f"https://doi.org/10.1234/example{i}",
        "publication_date": f"2025-11-{28 - i:02}",
        "type": "article",
        "abstract_inverted_index": inverted(),
        "ids": {},
        "authorships": [
            {
                "author": {"id": "https://openalex.org/A1"},
                "author_position": "last",
                "is_corresponding": True,
                "raw_affiliation_strings": ["Example University"],
            }
        ],
        "topics": [
            {"id": "https://openalex.org/T1", "display_name": "Cell regulation", "score": 0.9}
        ],
        "keywords": [
            {"id": "https://openalex.org/keywords/cells", "display_name": "Cells", "score": 0.8}
        ],
        "mesh": [{"descriptor_ui": "D001", "descriptor_name": "Gene Expression", "qualifiers": []}],
        "open_access": {"is_oa": False, "oa_status": "closed"},
        **updates,
    }


def document(data, url="https://api.openalex.org/works"):
    body = json.dumps(data).encode()
    return Document(
        url, url, body, "application/json", hashlib.sha256(body).hexdigest(), now(), False
    )


@pytest.fixture
def publications(tmp_path, connection):
    pid = new_id()
    with connection:
        connection.execute(
            "INSERT INTO entities(id,kind,created_at) VALUES (?,?,?)", (pid, "researcher", now())
        )
        connection.execute(
            "INSERT INTO researchers(id,name,official_profile) VALUES (?,?,?)",
            (pid, "Ada Example", "https://example.org/ada"),
        )
    person = dict(connection.execute("SELECT * FROM researchers WHERE id=?", (pid,)).fetchone())
    db = storage.connect(tmp_path / "publications.sqlite")
    storage.sync_refs(db, connection, tmp_path / "test.sqlite", [person])
    with db:
        db.execute(
            "UPDATE researcher_refs SET openalex_id='A1',identity_status='verified',"
            "benchmark_status='match'"
        )
    yield db, person
    db.close()


class FakeHTTP:
    settings = Settings()
    refresh = False
    stats = {"cache_hits": 0}

    def __init__(self, works):
        self.works = works
        self.requests = []

    def api(self, path, params=None, **kwargs):
        self.requests.append((path, params))
        result = (
            {"results": self.works}
            if path == "works"
            else next(w for w in self.works if w["id"].endswith(path.split("/")[-1]))
        )
        return result, document(result)

    def get(self, *args, **kwargs):
        raise Unavailable("Not available")


def test_abstract_index_and_rejection():
    assert inverted_abstract(inverted()) == TEXT
    assert inverted_abstract({"broken": [2]}) is None
    assert inverted_abstract({"a": [0], "b": [0]}) is None
    assert clean_abstract(TEXT + "...") is None
    assert clean_abstract("Sign in to read " + TEXT) is None


@pytest.mark.parametrize("mode", ["metadata", "jsonld", "section"])
def test_html_abstract_identity_and_boundaries(mode):
    if mode == "metadata":
        body = f'<meta name="citation_abstract" content="{TEXT}">'
    elif mode == "jsonld":
        body = (
            '<script type="application/ld+json">'
            + json.dumps({"@type": "ScholarlyArticle", "headline": "Test paper", "abstract": TEXT})
            + "</script>"
        )
    else:
        body = (
            f"<h2>Abstract</h2><h3>Background</h3><p>{TEXT}</p>"
            "<h2>Introduction</h2><p>NOT ABSTRACT</p>"
        )
    html = "<h1>Test paper</h1>" + body
    found = html_abstract(html, "Test paper")
    assert found and TEXT in found[0] and "NOT ABSTRACT" not in found[0]
    assert html_abstract(html, "Another paper") is None
    assert (
        html_abstract(
            '<meta name="citation_doi" content="10.1234/wrong">' + html,
            "Test paper",
            "10.1234/right",
        )
        is None
    )


def test_profile_identifiers_not_cited_authors():
    html = (
        '<main><a href="https://orcid.org/0000-0002-7074-4051">ORCID</a>'
        '<a href="https://openalex.org/A123">OpenAlex</a><div class="publications">'
        '<a href="https://orcid.org/0000-0002-9201-4420">Coauthor</a>'
        '<a href="https://doi.org/10.1234/known">Paper</a></div></main>'
    )
    found = identifiers(html, "https://example.org/ada")
    assert found["authors"] == ["A123"] and found["orcids"] == ["0000-0002-7074-4051"]
    assert found["dois"] == ["10.1234/known"]


def test_cache_offline_replay_secrets_and_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.publications.http.time.sleep", lambda _: None)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"results": [{"id": "A1"}]})

    settings = Settings(cache_dir=str(tmp_path))
    h = CachedHTTP(
        settings, key="secret-value", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    h.api("authors", {"search": "Ada", "per_page": 1})
    h.api("authors", {"per_page": 1, "search": "Ada"})
    assert len(requests) == 1
    assert requests[0].headers["Authorization"] == "Bearer secret-value"
    assert all(b"secret-value" not in f.read_bytes() for f in tmp_path.iterdir())
    h.close()
    offline = CachedHTTP(
        settings,
        offline=True,
        key="",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _: pytest.fail("offline network"))
        ),
    )
    assert offline.api("authors", {"search": "Ada", "per_page": 1})[0]["results"]
    with pytest.raises(Unavailable, match="Offline cache miss"):
        offline.api("authors/A2")
    offline.close()
    refresh = CachedHTTP(
        settings,
        refresh=True,
        key="x",
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500))),
    )
    assert refresh.api("authors", {"search": "Ada", "per_page": 1})[0]["results"]
    refresh.close()


def test_rate_limit_persisted_between_runs(tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.publications.http.time.sleep", lambda _: None)
    settings = Settings(cache_dir=str(tmp_path))
    h = CachedHTTP(
        settings,
        key="x",
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(429, headers={"Retry-After": "3600"})
            )
        ),
    )
    with pytest.raises(Cooldown):
        h.api("authors/A1")
    h.close()
    h = CachedHTTP(
        settings,
        key="x",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _: pytest.fail("cooldown ignored"))
        ),
    )
    with pytest.raises(Cooldown):
        h.api("authors/A2")
    h.close()


def test_html_robots_redirect_and_body_limit(tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.publications.http.time.sleep", lambda _: None)
    monkeypatch.setattr("atlas.publications.http.Fetcher.check_url", lambda *args: None)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /blocked")
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "/page"})
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text="x" * 101)

    h = CachedHTTP(
        Settings(cache_dir=str(tmp_path), max_html_bytes=100),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(Unavailable, match="robots.txt disallows"):
        h.get("https://example.org/blocked", html=True)
    with pytest.raises(Unavailable, match="body limit"):
        h.get("https://example.org/redirect", html=True)
    h.close()


def test_newest_five_backfill_and_repeat_stability(publications, monkeypatch):
    db, p = publications
    works = [work(i) for i in range(1, 9)]
    works[0]["abstract_inverted_index"] = None
    works[1]["publication_date"] = "2999-01-01"
    h = FakeHTTP(works)
    run = storage.begin_run(db, "test", {})
    result = collection.collect(db, h, [p], run)
    assert result[0]["selected"] == 5
    assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == 5
    assert db.execute("SELECT count(*) FROM publication_terms").fetchone()[0] == 15
    assert db.execute("SELECT count(*) FROM authorships").fetchone()[0] == 5
    assert db.execute("SELECT rank FROM selections ORDER BY rank").fetchall()[-1][0] == 5
    collection.collect(db, h, [p], run)
    assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == 5
    assert db.execute("SELECT count(*) FROM abstract_observations").fetchone()[0] == 5
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_shared_work_multiple_authorships_and_identity_gate(publications):
    db, p = publications
    p2 = {**p, "id": "second", "name": "Second Example"}
    with db:
        db.execute(
            "INSERT INTO researcher_refs VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "second",
                "Second Example",
                "main.sqlite",
                "A2",
                None,
                "verified",
                "match",
                "{}",
                now(),
            ),
        )
    w = work()
    w["authorships"].append(
        {"author": {"id": "https://openalex.org/A2"}, "author_position": "first"}
    )
    h = FakeHTTP([w])
    run = storage.begin_run(db, "test", {})
    collection.collect(db, h, [p, p2], run)
    assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM authorships").fetchone()[0] == 2
    with db:
        db.execute("UPDATE researcher_refs SET benchmark_status='conflict' WHERE id=?", (p["id"],))
    assert collection.collect(db, h, [p], run)[0]["status"] == "identity_unverified"


def test_epmc_exact_identifier_and_mesh(publications):
    db, _ = publications
    w = work(abstract_inverted_index=None, ids={"pmid": "https://pubmed.ncbi.nlm.nih.gov/123"})

    class EPMC(FakeHTTP):
        def get(self, url, **kwargs):
            return document(
                {
                    "resultList": {
                        "result": [
                            {
                                "id": "123",
                                "source": "MED",
                                "doi": "10.1234/example1",
                                "title": w["title"],
                                "abstractText": TEXT,
                                "meshHeadingList": {
                                    "meshHeading": [
                                        {"descriptorName": "Cells", "descriptorUi": "D002"}
                                    ]
                                },
                            }
                        ]
                    }
                },
                url,
            )

    abstract, errors = collection.get_abstract(db, EPMC([w]), w, document(w))
    assert abstract["method"] == "europe_pmc" and not errors
    pid = collection.store_work(db, w, abstract, document(w), {})
    assert (
        db.execute(
            "SELECT source FROM publication_terms WHERE publication_id=? AND term_id='D002'", (pid,)
        ).fetchone()[0]
        == "europe_pmc"
    )


def test_conflicting_doi_requires_review(publications):
    db, _ = publications
    w = work()
    a = collection.abstract_observation(db, "W1", document(w), TEXT, "test")
    collection.store_work(db, w, a, document(w), {})
    assert collection.store_work(db, work(2, doi=w["doi"]), a, document(w), {}) is None
    assert db.execute("SELECT count(*) FROM reviews").fetchone()[0] == 1


def test_stale_researcher_reference_rejected(publications, connection, tmp_path):
    db, p = publications
    connection.execute("DELETE FROM researchers WHERE id=?", (p["id"],))
    connection.commit()
    with pytest.raises(ValueError, match="no longer exist"):
        storage.sync_refs(db, connection, tmp_path / "test.sqlite", [])


def test_no_name_only_identity_matching(publications, connection, monkeypatch):
    _, p = publications
    monkeypatch.setattr(
        identity,
        "profile_evidence",
        lambda *args: {"authors": [], "orcids": [], "dois": [], "pages": [], "errors": []},
    )

    class Names(FakeHTTP):
        def api(self, *args, **kwargs):
            data = {"results": [{"id": "https://openalex.org/A1", "display_name": p["name"]}]}
            return data, document(data)

    aid, _, evidence = identity.discover_author(connection, Names([]), p)
    assert aid is None and evidence["candidates"]


def test_explicit_orcid_identity_match_and_alias(publications, connection, monkeypatch):
    _, p = publications
    with connection:
        connection.execute("INSERT INTO entity_aliases VALUES (?,'name','Ash Example')", (p["id"],))
    monkeypatch.setattr(
        identity,
        "profile_evidence",
        lambda *args: {
            "authors": [],
            "orcids": ["0000-0002-7074-4051"],
            "dois": [],
            "pages": [],
            "errors": [],
        },
    )

    class ORCID(FakeHTTP):
        def api(self, *args, **kwargs):
            data = {
                "results": [
                    {
                        "id": "https://openalex.org/A1",
                        "display_name": "Ash Example",
                        "orcid": "https://orcid.org/0000-0002-7074-4051",
                    }
                ]
            }
            return data, document(data)

    aid, oid, _ = identity.discover_author(connection, ORCID([]), p)
    assert aid == "A1" and oid == "0000-0002-7074-4051"


def test_fifty_work_limit_and_missing_dates(publications):
    db, p = publications
    h = FakeHTTP(
        [
            work(i % 20 + 1, id=f"https://openalex.org/W{i}", publication_date=None)
            for i in range(60)
        ]
    )
    run = storage.begin_run(db, "test", {})
    row = collection.collect(db, h, [p], run)[0]
    assert row["selected"] == 0 and row["inspected"] == 50 and row["budget_exhausted"]


def test_benchmark_reads_after_discovery_and_does_not_seed(
    publications, connection, monkeypatch, tmp_path
):
    db, p = publications
    path = tmp_path / "reference.xlsm"
    path.write_bytes(b"not parsed by mock")
    monkeypatch.setattr(
        identity,
        "workbook_people",
        lambda path: [
            {
                "full_name": p["name"],
                "official_profile_url": p["official_profile"],
                "openalex_id": "A999",
                "orcid": "0000-0002-7074-4051",
            }
        ],
    )
    before = path.read_bytes()
    result = identity.benchmark(connection, db, path)
    assert result["counts"]["conflict"] == 1
    assert db.execute("SELECT openalex_id FROM researcher_refs").fetchone()[0] == "A1"
    assert path.read_bytes() == before


def test_failed_work_list_preserves_selection(publications):
    db, p = publications
    run = storage.begin_run(db, "test", {})
    collection.collect(db, FakeHTTP([work()]), [p], run)

    class Fails(FakeHTTP):
        def api(self, *args, **kwargs):
            raise Unavailable("blocked")

    assert collection.collect(db, Fails([]), [p], run)[0]["status"] == "source_unavailable"
    assert db.execute("SELECT count(*) FROM selections").fetchone()[0] == 1


def test_explicit_conflict_blocks_previous_identity(publications, connection, monkeypatch):
    db, p = publications
    monkeypatch.setattr(
        identity,
        "discover_author",
        lambda *args: (None, None, {"reason": "Conflicting identifiers"}),
    )
    identity.resolve(connection, db, FakeHTTP([]), [p])
    assert db.execute("SELECT identity_status FROM researcher_refs").fetchone()[0] == "unresolved"


def test_null_author_fields_do_not_crash(publications, connection, monkeypatch):
    _, p = publications
    monkeypatch.setattr(
        identity,
        "profile_evidence",
        lambda *args: {
            "authors": [],
            "orcids": [],
            "dois": ["10.1234/x"],
            "pages": [],
            "errors": [],
        },
    )

    class NullAuthor(FakeHTTP):
        def api(self, *args, **kwargs):
            data = {
                "results": [
                    {
                        "id": "https://openalex.org/A1",
                        "display_name": p["name"],
                        "display_name_alternatives": None,
                        "last_known_institutions": None,
                        "affiliations": None,
                    }
                ]
            }
            return data, document(data)

    assert identity.discover_author(connection, NullAuthor([]), p)[0] is None


def test_manual_identity_survives_rerun(publications, connection, monkeypatch):
    db, p = publications
    with db:
        db.execute("UPDATE researcher_refs SET identity_status='manual',benchmark_status='manual'")
    monkeypatch.setattr(
        identity, "discover_author", lambda *args: pytest.fail("manual mapping rediscovered")
    )
    assert identity.resolve(connection, db, FakeHTTP([]), [p])[0]["status"] == "manual"


def test_publication_commands_do_not_migrate_main_database(
    publications, connection, tmp_path, capsys
):
    from atlas.cli import main

    db, p = publications
    connection.commit()
    path = tmp_path / "test.sqlite"
    before = path.read_bytes()
    assert (
        main(
            [
                "--db",
                str(path),
                "publications",
                "report",
                "--publications-db",
                str(tmp_path / "publications.sqlite"),
            ]
        )
        == 0
    )
    assert path.read_bytes() == before
    assert "foreign_key_errors" in capsys.readouterr().out


def test_html_scraping_fallback(publications):
    db, _ = publications
    w = work(
        abstract_inverted_index=None,
        doi=None,
        primary_location={"landing_page_url": "https://example.org/paper"},
    )

    class HTML(FakeHTTP):
        def get(self, url, **kwargs):
            body = f"<h1>{w['title']}</h1><h2>Abstract</h2><p>{TEXT}</p><h2>References</h2>"
            return Document(
                url,
                url,
                body.encode(),
                "text/html",
                hashlib.sha256(body.encode()).hexdigest(),
                now(),
                False,
            )

    result, _ = collection.get_abstract(db, HTML([w]), w, document(w))
    assert result["method"] == "html_section" and result["text"] == TEXT


def test_refreshed_abstract_and_failed_refresh_preservation(publications):
    db, _ = publications
    w = work()
    first, _ = collection.get_abstract(db, FakeHTTP([w]), w, document(w))
    new = TEXT + " This result extends our understanding of developmental control."
    fresh = work(abstract_inverted_index=inverted(new))
    h = FakeHTTP([fresh])
    h.refresh = True
    second, _ = collection.get_abstract(db, h, fresh, document(fresh))
    assert second["text"] == new and second["content_hash"] != first["content_hash"]
    broken = work(abstract_inverted_index=None)
    retained, _ = collection.get_abstract(db, h, broken, document(broken))
    assert retained["text"] == new


def test_html_limit_does_not_apply_to_api_json(tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.publications.http.time.sleep", lambda _: None)
    h = CachedHTTP(
        Settings(cache_dir=str(tmp_path), max_html_bytes=100),
        key="x",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"data": "x" * 200}))
        ),
    )
    assert len(h.api("works/W1")[0]["data"]) == 200
    h.close()


def test_url_labelled_group_link_is_discovered():
    result = identifiers(
        '<main><a href="https://example.org/research-groups/example">https://example.org/research-groups/example</a></main>',
        "https://example.org/profile",
    )
    assert result["links"] == ["https://example.org/research-groups/example"]


def test_exhausted_budget_headers_block_subsequent_requests(tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.publications.http.time.sleep", lambda _: None)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={"id": "W1"},
            headers={"X-RateLimit-Remaining-USD": "0", "X-RateLimit-Reset": "3600"},
        )

    h = CachedHTTP(
        Settings(cache_dir=str(tmp_path)),
        key="x",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert h.api("works/W1")[0]["id"] == "W1"
    with pytest.raises(Cooldown):
        h.api("works/W2")
    assert len(calls) == 1
    h.close()


def test_robots_redirect_alias_cache_avoids_refetch(tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.publications.http.time.sleep", lambda _: None)
    monkeypatch.setattr("atlas.publications.http.Fetcher.check_url", lambda *args: None)
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/old":
            return httpx.Response(302, headers={"Location": "/new"})
        return httpx.Response(
            200, text="<h1>Test paper</h1>", headers={"Content-Type": "text/html"}
        )

    h = CachedHTTP(
        Settings(cache_dir=str(tmp_path)),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert h.get("https://example.org/old", html=True).final_url.endswith("/new")
    h.get("https://example.org/new", html=True)
    assert calls.count("/new") == 1
    h.close()
    h = CachedHTTP(Settings(cache_dir=str(tmp_path)), offline=True)
    assert h.get("https://example.org/new", html=True).cached
    h.close()


def test_new_selections_preserve_displaced_publications(publications):
    db, p = publications
    run = storage.begin_run(db, "test", {})
    collection.collect(db, FakeHTTP([work(i) for i in range(1, 6)]), [p], run)
    newer = work(20, publication_date="2026-01-01")
    collection.collect(db, FakeHTTP([newer, *[work(i) for i in range(1, 6)]]), [p], run)
    assert db.execute("SELECT count(*) FROM selections").fetchone()[0] == 5
    assert db.execute("SELECT count(*) FROM publications").fetchone()[0] == 6
    assert db.execute("SELECT count(*) FROM authorships").fetchone()[0] == 6


def test_refreshed_terms_replace_source_contribution(publications):
    db, _ = publications
    w = work()
    a = collection.abstract_observation(db, "W1", document(w), TEXT, "test")
    pid = collection.store_work(db, w, a, document(w), {})
    assert (
        db.execute(
            "SELECT count(*) FROM publication_terms WHERE publication_id=?", (pid,)
        ).fetchone()[0]
        == 3
    )
    w["topics"] = []
    w["keywords"] = []
    w["mesh"] = []
    collection.store_work(db, w, a, document(w), {})
    assert (
        db.execute(
            "SELECT count(*) FROM publication_terms WHERE publication_id=?", (pid,)
        ).fetchone()[0]
        == 0
    )


def test_disputed_identifier_is_not_automatically_verified(publications, connection):
    db, p = publications
    with connection:
        connection.execute(
            "INSERT INTO external_identifiers VALUES (?,?,?,?)",
            (p["id"], "openalex", "A1", "disputed"),
        )
    assert not identity.accept_identity(connection, db, p, "A1", None, {"method": "profile_orcid"})
    assert (
        connection.execute("SELECT verification_status FROM external_identifiers").fetchone()[0]
        == "disputed"
    )


def test_repository_preprint_labelled_article_does_not_qualify(publications):
    db, p = publications
    preprint = work(
        1, primary_location={"version": "submittedVersion", "source": {"type": "repository"}}
    )
    published = work(
        2, primary_location={"version": "publishedVersion", "source": {"type": "journal"}}
    )
    run = storage.begin_run(db, "test", {})
    collection.collect(db, FakeHTTP([preprint, published]), [p], run)
    assert db.execute("SELECT openalex_id FROM publications").fetchone()[0] == "W2"
    assert (
        db.execute("SELECT count(*) FROM attempts WHERE outcome='excluded_preprint'").fetchone()[0]
        == 1
    )


def test_empty_api_lookup_uses_negative_cache_lifetime(tmp_path, monkeypatch):
    import time

    monkeypatch.setattr("atlas.publications.http.time.sleep", lambda _: None)
    h = CachedHTTP(
        Settings(cache_dir=str(tmp_path)),
        key="x",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": []}))
        ),
    )
    h.api("authors", {"search": "Nobody"}, days=30)
    indices = [json.loads(p.read_text()) for p in tmp_path.glob("request-*.json")]
    assert len(indices) == 1 and 86000 < indices[0]["expires_at"] - time.time() < 86500
    h.close()
