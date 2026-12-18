"""Identity-policy regressions use only inline synthetic data and temporary databases."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from atlas.cli import main
from atlas.db import now
from atlas.publications import identity
from atlas.publications.extraction import identifiers, orcid
from atlas.publications.http import Document, Settings
from atlas.publications.matching import choose_context_match

OID = "0000-0002-7074-4051"
ALT = "0000-0001-7049-7129"


@pytest.mark.parametrize(
    "value",
    [
        OID,
        "https://orcid.org/" + OID,
        "https://example.org/search?query=AUTHORID%3A" + OID,
        "https://example.org/?orcid=0000000270744051",
        "ORCID: https://orcid.org/" + OID,
        "0000 0002 7074 4051",
        "0000\u20110002\u20117074\u20114051",
        "https://example.org/?q=AUTHORID%253A" + OID,
    ],
)
def test_orcid_formats_keep_checksum(value):
    assert orcid(value) == OID
    assert orcid(value.replace("4051", "4052")) is None


def test_third_party_orcid_and_unlabelled_compact_numbers():
    data = identifiers(
        f'<main><a href="https://example.org/search?query=AUTHORID%3A{OID}">Publications</a><a href="https://example.org/article/0000000170497129">Paper</a></main>',
        "https://example.org/profile",
    )
    assert data["orcids"] == [OID]


def test_person_jsonld_does_not_extract_another_person():
    graph = [
        {
            "@type": "Person",
            "name": "Ada Example",
            "identifier": {"propertyID": "ORCID", "value": OID},
        },
        {"@type": "Person", "name": "Someone Else", "sameAs": ["https://orcid.org/" + ALT]},
    ]
    html = '<script type="application/ld+json">' + json.dumps({"@graph": graph}) + "</script>"
    assert identifiers(html, "https://example.org", names=["Ada Example"])["orcids"] == [OID]


def test_group_section_accepts_person_named_biography_url():
    html = '<main><h2>Research Group Links</h2><a href="/research/ada-example/biography">https://example.org/research/ada-example/biography</a></main>'
    assert identifiers(html, "https://example.org/ada")["links"] == [
        "https://example.org/research/ada-example/biography"
    ]


def author(aid="A1", name="Ada Example", oid=OID, topics=(), institutions=()):
    return {
        "id": "https://openalex.org/" + aid,
        "display_name": name,
        "orcid": oid,
        "observed_orcids": [oid] if oid else [],
        "topics": [{"display_name": t} for t in topics],
        "last_known_institutions": [{"display_name": n} for n in institutions],
    }


def test_reviewed_directory_unique_author_needs_no_doi_or_current_affiliation():
    context = {
        "listings": [{"directory_url": "https://example.org/people"}],
        "institutions": ["Current University"],
        "text": "",
    }
    aid, method, _ = choose_context_match(
        [author(institutions=["Previous University"])], context, ""
    )
    assert aid == "A1" and method == "unique_name_reviewed_directory"
    assert choose_context_match([author()], {"listings": []}, "")[0] is None


def test_biography_institution_supports_missing_current_affiliation():
    candidates = [
        author(institutions=["Old University"]),
        author("A2", oid=ALT, institutions=["Other University"]),
    ]
    context = {"listings": [{}], "institutions": ["Current University"], "text": ""}
    aid, method, _ = choose_context_match(
        candidates, context, "Ada earned a doctorate at Old University."
    )
    assert aid == "A1" and method == "directory_positive_affiliation"


def test_research_context_distinguishes_same_name_without_affiliations():
    candidates = [
        author(topics=["Bacterial genomics and pathogen evolution"]),
        author("A2", oid=ALT, topics=["Clinical psychology and childhood behaviour"]),
    ]
    context = {
        "listings": [{}],
        "institutions": [],
        "text": "Bacterial genomics, pathogen evolution and antibiotic resistance.",
    }
    assert choose_context_match(candidates, context, "")[0] == "A1"


def test_ambiguous_context_is_not_resolved_by_first_result_or_work_count():
    candidates = [{**author(), "works_count": 1000}, author("A2", oid=ALT)]
    assert choose_context_match(candidates, {"listings": [{}]}, "")[0] is None


def test_alternate_orcid_resolves_to_primary(connection, monkeypatch):
    p = {"id": "synthetic", "name": "Ada Example"}
    evidence = {"authors": [], "orcids": [ALT], "dois": [], "pages": [], "errors": []}
    monkeypatch.setattr(identity, "profile_evidence", lambda *args: evidence.copy())
    monkeypatch.setattr(identity, "directory_context", lambda *args: {"labs": [], "listings": []})
    a = author()
    a["observed_orcids"] = [OID, ALT]

    class HTTP:
        settings = Settings()

        def api(self, *args, **kwargs):
            data = {"results": [a]}
            return data, SimpleNamespace(
                evidence=lambda: {"source_url": "https://api.openalex.org/authors"}
            )

    aid, oid, _ = identity.discover_author(connection, HTTP(), p)
    assert aid == "A1" and oid == OID


def test_distinct_same_name_orcids_remain_a_conflict(connection, monkeypatch):
    monkeypatch.setattr(
        identity,
        "profile_evidence",
        lambda *args: {"authors": [], "orcids": [OID, ALT], "dois": [], "pages": [], "errors": []},
    )
    monkeypatch.setattr(identity, "directory_context", lambda *args: {"labs": [], "listings": []})

    class HTTP:
        settings = Settings()

        def api(self, path, params, **kwargs):
            a = author() if OID in params["filter"] else author("A2", oid=ALT)
            return {"results": [a]}, SimpleNamespace(evidence=lambda: {})

    assert (
        identity.discover_author(connection, HTTP(), {"id": "x", "name": "Ada Example"})[0] is None
    )


def test_traversal_three_links_and_redirect_alias_deduplication():
    calls = []

    class HTTP:
        settings = Settings(identity_pages=4)

        def get(self, url, **kwargs):
            calls.append(url)
            if url.endswith("/profile"):
                body = '<main><a href="/group">Group page</a></main>'
            elif url.endswith("/group"):
                body = '<main><a href="https://lab.example.org/">Lab website</a></main>'
            else:
                body = f"<main>ORCID: https://orcid.org/{OID}</main>"
            return Document(url, url, body.encode(), "text/html", "hash", now(), False)

    e = identity.profile_evidence(HTTP(), {"official_profile": "https://example.org/profile"})
    assert e["orcids"] == [OID] and len(calls) == 3
    assert e["pages"][-1]["depth"] == 2


def test_settings_default_and_reviewed_upper_bounds():
    assert Settings().identity_pages == 4
    assert Settings(identity_pages=6).identity_pages == 6
    with pytest.raises(ValueError):
        Settings(identity_pages=7)


def test_read_only_inspection_never_opens_publications_database(
    connection, tmp_path, monkeypatch, capsys
):
    person = "test-person"
    with connection:
        connection.execute(
            "INSERT INTO entities(id,kind,created_at) VALUES (?,?,?)", (person, "researcher", now())
        )
        connection.execute("INSERT INTO researchers(id,name) VALUES (?,?)", (person, "Ada Example"))
    main_path = tmp_path / "test.sqlite"
    absent = tmp_path / "must-not-exist.sqlite"
    before = hashlib.sha256(main_path.read_bytes()).hexdigest()
    monkeypatch.setattr(
        "atlas.publications.cli.storage.researchers",
        lambda *args, **kwargs: [{"id": person, "name": "Ada Example"}],
    )
    monkeypatch.setattr(
        identity,
        "inspect_identities",
        lambda *args: [
            {
                "id": person,
                "name": "Ada Example",
                "status": "identified",
                "openalex_id": "A1",
                "orcid": OID,
            }
        ],
    )
    assert (
        main(
            [
                "--db",
                str(main_path),
                "publications",
                "inspect-identities",
                "--publications-db",
                str(absent),
                "--cache-dir",
                str(tmp_path / "cache"),
                "--offline",
            ]
        )
        == 0
    )
    assert not absent.exists() and hashlib.sha256(main_path.read_bytes()).hexdigest() == before
    assert json.loads(capsys.readouterr().out)["read_only"]


def test_scientific_speciality_beats_generic_genomics_label():
    microbial = author(topics=["Bacterial genetics, antibiotic resistance and epidemiology"])
    microbial["topics"][0]["subfield"] = {"display_name": "Microbiology"}
    clinical = author("A2", oid=ALT, topics=["Genomics and rare disorders"])
    context = {
        "listings": [{}],
        "labs": [{"research_title": "Applied microbial genomics"}],
        "text": (
            "We study bacterial populations, microbial pathogens, antibiotic resistance "
            "and epidemiology."
        ),
    }
    assert choose_context_match([clinical, microbial], context, "")[0] == "A1"


def test_corroborated_career_history_not_vetoed_by_unidentified_fragments():
    primary = author(institutions=["Old Institute", "Earlier University"])
    fragment = author("A2", oid=None, topics=["Computational algorithms and population evolution"])
    context = {
        "listings": [{}],
        "text": "computational algorithms population evolution",
        "institutions": [],
    }
    aid, method, _ = choose_context_match(
        [fragment, primary], context, "Previously at Old Institute and Earlier University."
    )
    assert aid == "A1" and method == "directory_career_context"


def test_batched_doi_corroboration_does_not_require_matching_institution(connection, monkeypatch):
    monkeypatch.setattr(
        identity,
        "profile_evidence",
        lambda *args: {
            "authors": [],
            "orcids": [],
            "dois": ["10.1234/paper"],
            "pages": [],
            "errors": [],
        },
    )
    monkeypatch.setattr(identity, "directory_context", lambda *args: {"labs": [], "listings": []})
    requests = []

    class HTTP:
        settings = Settings()

        def api(self, path, params, **kwargs):
            requests.append((path, params))
            data = (
                {"results": [author(), author("A2", oid=ALT)]}
                if path == "authors"
                else {
                    "results": [
                        {
                            "doi": "10.1234/paper",
                            "authorships": [{"author": {"id": "https://openalex.org/A2"}}],
                        }
                    ]
                }
            )
            return data, SimpleNamespace(
                evidence=lambda: {"source_url": "https://api.openalex.org/" + path}
            )

    aid, _, evidence = identity.discover_author(
        connection, HTTP(), {"id": "test", "name": "Ada Example"}
    )
    assert aid == "A2" and evidence["method"] == "name_exact_doi"
    assert len([p for p in requests if p[0] == "works"]) == 1
    assert "A1|A2" in requests[-1][1]["filter"]


def test_redirect_alias_does_not_consume_content_budget():
    class HTTP:
        settings = Settings(identity_pages=2)

        def get(self, url, **kwargs):
            if url.endswith("/target"):
                text = f"<main>ORCID {OID}</main>"
                final = url
            else:
                text = (
                    '<main><a href="/alias">Lab website</a>'
                    '<a href="/target">Group website</a></main>'
                )
                final = "https://example.org/profile"
            return Document(url, final, text.encode(), "text/html", "hash", now(), False)

    result = identity.profile_evidence(HTTP(), {"official_profile": "https://example.org/profile"})
    assert result["orcids"] == [OID] and len(result["pages"]) == 2


def test_publication_and_social_links_are_not_crawled_as_profiles():
    html = (
        '<main><p>Research Group Links</p><p><a href="/bio">Biography</a></p>'
        '<p><a href="https://facebook.com/group">Group website</a></p>'
        '<p><a href="/cv.pdf">Lab website</a></p></main>'
    )
    result = identifiers(html, "https://example.org/person")
    assert result["links"] == ["https://example.org/bio"]


def test_supplementary_sources_require_review_reason_and_valid_types():
    with pytest.raises(ValueError):
        Settings(
            identity_sources={
                "https://example.org/profile": {"profiles": ["https://example.org/bio"]}
            }
        )
    with pytest.raises(ValueError):
        Settings(
            identity_sources={
                "https://example.org/profile": {
                    "profiles": "https://example.org/bio",
                    "reason": "Reviewed",
                }
            }
        )
    with pytest.raises(ValueError):
        Settings(
            identity_sources={
                "https://example.org/profile": {
                    "profiles": ["file:///etc/hosts"],
                    "reason": "Reviewed",
                }
            }
        )
