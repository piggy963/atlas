import json
import socket
from pathlib import Path

import httpx
import pytest
from test_processing import CAPTURE, ORG, collect_pair

from atlas.db import report
from atlas.descriptions import bounded, extract_description, relevant_links
from atlas.evidence import override_field
from atlas.fetch import AccessBlocked, Fetcher, Page
from atlas.processing import reconcile
from atlas.profiles import enrich_profiles
from atlas.summaries import contact_options, summary_sources

PROFILES = Path(__file__).parent / "fixtures" / "genetics_profiles"


@pytest.mark.parametrize(
    "name", ["hocher", "salje", "sawarkar", "rostovskaya", "jiggins", "collepardo"]
)
def test_cached_genetics_failures_recovered(name):
    text = (PROFILES / (name + ".html")).read_text()
    paragraphs, method = extract_description(text, trusted=True)
    assert paragraphs
    assert len(paragraphs) <= 3
    assert len("\n\n".join(paragraphs)) <= 6000
    assert method == ("fallback" if name == "collepardo" else "explicit")
    result = " ".join(paragraphs).lower()
    assert "contact details" not in result
    assert "join us" not in result
    assert "send an email" not in result
    assert "group leader:" not in result


@pytest.mark.parametrize("tag", ["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "p", "div"])
@pytest.mark.parametrize(
    "heading",
    [
        "Research Interests:",
        "RESEARCH INTEREST：",
        "Our research —",
        " Research   Summary ",
        "Research overview.",
    ],
)
def test_heading_variations_without_main(tag, heading):
    html = (
        f"<article><{tag}>{heading}</{tag}><p>We study DNA repair.</p>"
        "<b>Contact:</b><p>Secret email.</p></article>"
    )
    paragraphs, method = extract_description(html, trusted=True)
    assert paragraphs == ["We study DNA repair."]
    assert method == "explicit"


def test_fallback_requires_research_and_lab_context():
    text = (
        "Our lab studies genome regulation and develops computational methods "
        "to explain chromatin organisation."
    )
    html = (
        f"<article><h1>Ada Example Lab</h1><p>{text}</p>"
        "<p>We use genomic experiments and computational modelling to investigate mechanisms.</p>"
        "<h2>Biography</h2><p>Ada was born in Cambridge and studied genetics.</p></article>"
    )
    assert extract_description(html)[0] == []
    paragraphs, method = extract_description(html, identities=["Ada Example"])
    assert paragraphs[0] == text
    assert method == "fallback"
    assert "born" not in " ".join(paragraphs)
    assert (
        extract_description(
            "<main><p>Our university offers many courses and degree programmes.</p></main>",
            trusted=True,
        )[0]
        == []
    )


def test_limits_and_lists():
    html = (
        "<main><h2>Research</h2><p>We study DNA repair.</p>"
        "<ul><li>We investigate mutations.</li><li>We measure cellular changes.</li></ul>"
        "<p>We develop genomic models.</p><p>This fourth paragraph must be omitted.</p></main>"
    )
    paragraphs, _ = extract_description(html, trusted=True)
    assert len(paragraphs) == 3
    assert "cellular changes" in paragraphs[1]
    assert "fourth" not in " ".join(paragraphs)
    result = bounded(["A scientific sentence. " * 400, "Another paragraph."])
    assert len("\n\n".join(result)) <= 6000
    assert result[-1].endswith(".")


def test_relevant_links_include_navigation_but_exclude_noise():
    links = relevant_links(
        """<nav><a href='/research'>Research</a><a href='/about'>About</a></nav>
      <main><a href='https://external.example'>Group website</a>
      <a href='https://twitter.com/example'>Lab website</a>
      <a href='/papers.pdf'>Research</a><a href='/login'>Research</a>
      <a href='https://other.example/research'>Research</a></main>""",
        "https://lab.example/",
        role="lab_website",
    )
    assert [(r[0], r[1]) for r in links] == [
        (0, "https://external.example/"),
        (1, "https://lab.example/research"),
        (2, "https://lab.example/about"),
    ]


def fake_page(url, html, date=CAPTURE, status=200):
    return Page(url, url, date, status, "hash", "cached.html", "text/html", html)


def test_append_refresh_deduplicate_preserve_manual_and_failed(
    connection, lab_source, pi_source, tmp_path, monkeypatch
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    source = lab_source.model_copy(update={"access_reviewed": True})
    original = "We study DNA repair and the mechanisms of genomic stability in human cells."
    extra = (
        "Our lab investigates protein folding and the response to environmental stress in yeast."
    )
    pages = {
        "root": (
            f"<main><h1>Example Group</h1><h2>Research</h2><p>{original}</p>"
            '<a href="https://lab.example/">Lab website</a></main>'
        ),
        "extra": f"<main><h2>Research interests</h2><p>{original}</p><p>{extra}</p></main>",
    }
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: fake_page(url, pages["extra" if "lab.example" in url else "root"]),
    )
    result = enrich_profiles(connection, source, tmp_path / "cache")
    assert result["complete"] == 1
    reconcile(connection, ORG)
    lab = connection.execute("SELECT * FROM labs").fetchone()
    lid = lab["id"]
    assert lab["summary"].count(original) == 1
    assert extra in lab["summary"]
    assert len(summary_sources(connection, lid)) == 2
    assert len({r["source_url"] for r in summary_sources(connection, lid)}) == 2
    snapshot = lab["summary"]
    enrich_profiles(connection, source, tmp_path / "cache")
    reconcile(connection, ORG)
    assert connection.execute("SELECT summary FROM labs").fetchone()[0] == snapshot
    replacement = "Our lab investigates the mechanisms of protein transport within bacterial cells."
    pages["extra"] = f"<main><h2>Research</h2><p>{replacement}</p></main>"
    enrich_profiles(connection, source, tmp_path / "cache")
    reconcile(connection, ORG)
    text = connection.execute("SELECT summary FROM labs").fetchone()[0]
    assert extra not in text and replacement in text and original in text
    monkeypatch.setattr(Fetcher, "fetch", lambda self, url: fake_page(url, "Not found", status=404))
    enrich_profiles(connection, source, tmp_path / "cache")
    reconcile(connection, ORG)
    assert connection.execute("SELECT summary FROM labs").fetchone()[0] == text
    override_field(connection, lid, "summary", "Human corrected description", "Reviewed")
    reconcile(connection, ORG)
    assert (
        connection.execute("SELECT summary FROM labs").fetchone()[0]
        == "Human corrected description"
    )
    assert summary_sources(connection, lid) == []


def test_budget_and_field_completeness(connection, lab_source, pi_source, tmp_path, monkeypatch):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    source = lab_source.model_copy(
        update={
            "access_reviewed": True,
            "profile": lab_source.profile.model_copy(update={"role": "lab_website"}),
        }
    )
    visits = []

    def fetch(self, url):
        visits.append(url)
        return fake_page(
            url,
            "<main><h1>Example Group</h1>"
            + "".join(f'<a href="/research/{i}">Research</a>' for i in range(20))
            + "</main>",
        )

    monkeypatch.setattr(Fetcher, "fetch", fetch)
    result = enrich_profiles(connection, source, tmp_path / "cache")
    assert len(visits) == 6 and len(set(visits)) == 6
    assert result["complete"] == 0 and result["incomplete"] == 1
    assert "exhausted_traversal_budget" in result["labs"][0]["reasons"]
    reconcile(connection, ORG)
    status = report(connection)["lab_completeness"][0]
    assert not status["complete"] and "missing_summary" in status["reasons"]
    lid = connection.execute("SELECT id FROM labs").fetchone()[0]
    assert contact_options(connection, lid)[0]["kind"] == "website"
    connection.execute("UPDATE labs SET summary='Description',research_title=NULL")
    assert report(connection)["lab_completeness"][0]["reasons"] == ["missing_title"]
    connection.execute("UPDATE labs SET research_title='Topic'")
    assert report(connection)["lab_completeness"][0]["complete"]


def public_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def test_external_http_redirect_robots_and_private_destinations(lab_source, tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.fetch.socket.getaddrinfo", public_dns)
    monkeypatch.setattr("atlas.fetch.time.sleep", lambda _: None)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /blocked")
        if request.url.host == "www.gen.cam.ac.uk":
            return httpx.Response(302, headers={"location": "http://external.example/"})
        return httpx.Response(
            200, text="<main>Research</main>", headers={"content-type": "text/html"}
        )

    with Fetcher(lab_source, tmp_path, external=True) as fetcher:
        fetcher.client.close()
        fetcher.client = httpx.Client(transport=httpx.MockTransport(handler))
        assert fetcher.fetch(lab_source.url).final_url == "http://external.example/"
        assert "http://external.example/robots.txt" in requests
        with pytest.raises(AccessBlocked):
            fetcher.fetch("http://external.example/blocked")
        monkeypatch.setattr(
            "atlas.fetch.socket.getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("127.0.0.1", 80))]
        )
        with pytest.raises(AccessBlocked, match="Non-public"):
            fetcher.fetch("http://internal.example/")


def test_aggregate_cap(connection, lab_source, pi_source, tmp_path, monkeypatch):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    from atlas.db import new_id

    candidate = connection.execute("SELECT * FROM candidates WHERE kind='lab'").fetchone()
    for i in range(5):
        fid = new_id()
        connection.execute(
            "INSERT INTO fetches(id,run_id,requested_url,final_url,observed_at,acquisition) "
            "SELECT ?,run_id,?,?,?,'replay' FROM fetches LIMIT 1",
            (fid, f"https://lab{i}.example/", f"https://lab{i}.example/", CAPTURE),
        )
        text = (chr(65 + i) * 30 + " ") * 190
        connection.execute(
            "INSERT INTO description_observations VALUES (?,?,?,?,?,?,?)",
            (
                candidate["id"],
                fid,
                f"https://lab{i}.example/",
                "explicit",
                json.dumps([text]),
                CAPTURE,
                "test",
            ),
        )
    reconcile(connection, ORG)
    summary = connection.execute("SELECT summary FROM labs").fetchone()[0]
    assert 19000 < len(summary) <= 20000


def test_depth_limit_and_cooldown_other_hosts(
    connection, lab_source, pi_source, tmp_path, monkeypatch
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    source = lab_source.model_copy(update={"access_reviewed": True})
    visits = []

    def fetch(self, url):
        visits.append(url)
        if "blocked.example" in url:
            raise AccessBlocked("Cooling down", host="blocked.example", host_wide=True)
        if "lab.example/research" in url:
            return fake_page(
                url,
                "<h2>Research</h2><p>We study DNA repair.</p>"
                '<a href="/research/deeper">Research</a>',
            )
        if "lab.example" in url:
            return fake_page(
                url,
                '<h2>Research</h2><p>We study protein folding.</p><a href="/research">Research</a>',
            )
        return fake_page(
            url,
            "<h1>Example Group</h1>"
            '<a href="https://blocked.example/">Group website</a>'
            '<a href="https://lab.example/">Lab website</a>',
        )

    monkeypatch.setattr(Fetcher, "fetch", fetch)
    result = enrich_profiles(connection, source, tmp_path / "cache")
    assert result["complete"] == 1
    assert "https://lab.example/research" in visits
    assert "https://lab.example/research/deeper" not in visits


def test_no_url_uses_confirmed_pi_profile_without_copying_biography(
    connection, lab_source, pi_source, tmp_path, monkeypatch
):
    collect_pair(connection, lab_source, pi_source, tmp_path)
    connection.execute("UPDATE candidates SET url=NULL WHERE kind='lab'")
    reconcile(connection, ORG)
    source = lab_source.model_copy(update={"access_reviewed": True})
    visits = []

    def fetch(self, url):
        visits.append(url)
        if "lab.example" in url:
            return fake_page(url, "<h2>Research</h2><p>We study DNA repair.</p>")
        return fake_page(
            url,
            "<h1>Ada Example</h1><h2>Biography</h2>"
            "<p>Ada has worked at many universities and received awards.</p>"
            '<a href="https://lab.example/">Lab website</a>',
        )

    monkeypatch.setattr(Fetcher, "fetch", fetch)
    assert enrich_profiles(connection, source, tmp_path / "cache")["complete"] == 1
    reconcile(connection, ORG)
    text = connection.execute("SELECT summary FROM labs").fetchone()[0]
    assert text == "We study DNA repair."
    assert "/people/" in visits[0]


def test_legacy_summary_survives_repeat_assembly_and_cached_refresh(
    connection, lab_source, pi_source, tmp_path, monkeypatch
):
    from atlas.evidence import select_field

    collect_pair(connection, lab_source, pi_source, tmp_path)
    reconcile(connection, ORG)
    lab = connection.execute("SELECT * FROM labs").fetchone()
    fetch = connection.execute("SELECT * FROM fetches LIMIT 1").fetchone()
    select_field(
        connection,
        lab["id"],
        "summary",
        "Existing scientifically relevant summary.",
        fetch_id=fetch["id"],
        excerpt="Existing scientifically relevant summary.",
        priority=30,
        observed_at=CAPTURE,
    )
    source = lab_source.model_copy(update={"access_reviewed": True})
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: fake_page(url, "<h2>Research</h2><p>We study DNA repair.</p>"),
    )
    enrich_profiles(connection, source, tmp_path / "cache")
    reconcile(connection, ORG)
    first = connection.execute("SELECT summary FROM labs").fetchone()[0]
    reconcile(connection, ORG)
    assert connection.execute("SELECT summary FROM labs").fetchone()[0] == first
    assert "Existing scientifically relevant summary." in first


def test_institutional_navigation_and_recruitment_are_excluded():
    html = """<nav><a href='/research/other-group'>Research</a></nav><main>
      <a href='/postgraduate/projects'>Research projects</a>
      <a href='/facilities/training'>Research</a>
      <a href='https://lab.example'>Group website</a></main>"""
    assert relevant_links(html, "https://www.gen.cam.ac.uk/group") == [
        (0, "https://lab.example/", True)
    ]
    html = """<main><h1>Example Lab</h1><h2>Join Us</h2>
      <p>Our lab studies genetics and is recruiting enthusiastic students
      to join our programme.</p></main>"""
    assert extract_description(html, trusted=True)[0] == []


def test_robots_redirect_to_https(lab_source, tmp_path, monkeypatch):
    monkeypatch.setattr("atlas.fetch.socket.getaddrinfo", public_dns)
    monkeypatch.setattr("atlas.fetch.time.sleep", lambda _: None)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.scheme == "http":
            return httpx.Response(
                301, headers={"location": str(request.url).replace("http:", "https:")}
            )
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        return httpx.Response(200, text="<h2>Research</h2>", headers={"content-type": "text/html"})

    with Fetcher(lab_source, tmp_path, external=True) as fetcher:
        fetcher.client.close()
        fetcher.client = httpx.Client(transport=httpx.MockTransport(handler))
        assert fetcher.fetch("http://lab.example/").status_code == 200
    assert "https://lab.example/robots.txt" in requests


def test_excluded_observation_is_retained_but_never_assembled(
    connection, lab_source, pi_source, tmp_path, monkeypatch
):
    from atlas.evidence import decide

    collect_pair(connection, lab_source, pi_source, tmp_path)
    source = lab_source.model_copy(update={"access_reviewed": True})
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: fake_page(url, "<h2>Research</h2><p>We study DNA repair.</p>"),
    )
    enrich_profiles(connection, source, tmp_path / "cache")
    observation = connection.execute("SELECT * FROM description_observations").fetchone()
    decide(
        connection,
        ORG,
        "exclude_description",
        candidate_id=observation["candidate_id"],
        detail={
            "fetch_id": observation["fetch_id"],
            "parser_version": observation["parser_version"],
            "reason": "Test reviewed rejection",
        },
    )
    reconcile(connection, ORG)
    assert connection.execute("SELECT summary FROM labs").fetchone()[0] is None
    assert connection.execute("SELECT count(*) FROM description_observations").fetchone()[0] == 1


def test_contacts_prefer_confirmed_leader_email(connection, lab_source, pi_source, tmp_path):
    from atlas.db import new_id
    from atlas.evidence import assertion

    collect_pair(connection, lab_source, pi_source, tmp_path)
    reconcile(connection, ORG)
    lab = connection.execute("SELECT id FROM labs").fetchone()[0]
    person = connection.execute("SELECT id FROM researchers").fetchone()[0]
    aid = assertion(
        connection,
        person,
        "contact_email",
        "ada@example.org",
        evidence_type="manual",
        excerpt="Reviewed contact",
    )
    connection.execute(
        "INSERT INTO contact_routes VALUES (?,?,'email',?,?)",
        (new_id(), person, "ada@example.org", aid),
    )
    assert contact_options(connection, lab) == [{"kind": "email", "value": "ada@example.org"}]


def test_preformatted_micklem_page_and_publication_pointer():
    paragraphs, method = extract_description((PROFILES / "micklem.html").read_text(), trusted=True)
    assert method == "fallback" and len(paragraphs) == 3
    assert "interdisciplinary research group" in paragraphs[0]
    assert "antimicrobial resistance" in paragraphs[2]
    assert "Current lab members" not in "\n".join(paragraphs)
    paragraphs, method = extract_description(
        "<h2>Research</h2><p>Our lab studies computational biology.</p>"
        "<p>Please visit our publications page for our recent work.</p>",
        trusted=True,
    )
    assert paragraphs == ["Our lab studies computational biology."]


def test_targeted_enrichment_rejects_unknown_candidate(connection, lab_source, tmp_path):
    source = lab_source.model_copy(update={"access_reviewed": True})
    with pytest.raises(ValueError, match="Candidate"):
        enrich_profiles(connection, source, tmp_path / "cache", candidate_id="not-a-candidate")
    assert connection.execute("SELECT count(*) FROM collection_runs").fetchone()[0] == 0


def test_rejecting_selected_description_clears_it_but_keeps_observation(
    connection, lab_source, pi_source, tmp_path, monkeypatch
):
    from atlas.evidence import decide

    collect_pair(connection, lab_source, pi_source, tmp_path)
    source = lab_source.model_copy(update={"access_reviewed": True})
    monkeypatch.setattr(
        Fetcher,
        "fetch",
        lambda self, url: fake_page(
            url, "<h1>Ada Example Group</h1><h2>Research</h2><p>We study DNA repair.</p>"
        ),
    )
    enrich_profiles(connection, source, tmp_path / "cache")
    reconcile(connection, ORG)
    assert connection.execute("SELECT summary FROM labs").fetchone()[0]
    row = connection.execute("SELECT * FROM description_observations").fetchone()
    decide(
        connection,
        ORG,
        "exclude_description",
        candidate_id=row["candidate_id"],
        detail={
            "fetch_id": row["fetch_id"],
            "parser_version": row["parser_version"],
            "reason": "Reviewed",
        },
    )
    reconcile(connection, ORG)
    assert connection.execute("SELECT summary FROM labs").fetchone()[0] is None
    assert connection.execute("SELECT count(*) FROM description_observations").fetchone()[0] == 1
