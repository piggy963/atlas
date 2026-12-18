"""Explainable directory-backed identity evidence; no reference answers are consulted."""

import json
import math
import re
from collections import Counter

from atlas.publications.extraction import normalized, orcid, orcids


def author_orcids(author):
    ids = author.get("ids") or {}
    values = [
        author.get("orcid"),
        ids.get("orcid"),
        *(author.get("observed_orcids") or []),
        *(ids.get("observed_orcids") or []),
    ]
    return set().union(*(orcids(value) for value in values))


def primary_orcid(author):
    ids = author.get("ids") or {}
    return orcid(author.get("orcid") or ids.get("orcid"))


def directory_context(main, person):
    listings = []
    units = set()
    for row in main.execute(
        "SELECT c.source_key,c.url,s.id,s.url AS directory_url,s.organization_id,s.config_json "
        "FROM source_entity_mappings m JOIN candidates c ON c.id=m.candidate_id "
        "JOIN sources s ON s.id=c.source_id WHERE m.entity_id=? AND c.kind='researcher'",
        (person["id"],),
    ):
        config = json.loads(row["config_json"])
        if not config.get("access_reviewed") or not config.get("enabled"):
            continue
        listings.append(
            {
                "source_id": row["id"],
                "source_key": row["source_key"],
                "directory_url": row["directory_url"],
                "profile_url": row["url"],
            }
        )
        units.add(row["organization_id"])
    for _ in range(10):
        parents = (
            {
                r[0]
                for r in main.execute(
                    "SELECT parent_id FROM organization_relations WHERE child_id IN ("
                    + ",".join("?" for _ in units)
                    + ")",
                    tuple(units),
                )
            }
            if units
            else set()
        )
        if parents <= units:
            break
        units |= parents
    institutions = (
        [
            r[0]
            for r in main.execute(
                "SELECT name FROM organizations WHERE id IN (" + ",".join("?" for _ in units) + ")",
                tuple(units),
            )
        ]
        if units
        else []
    )
    labs = [
        dict(r)
        for r in main.execute(
            "SELECT DISTINCT l.id,l.name,l.website,l.research_title,l.summary FROM labs l "
            "JOIN lab_leadership ll ON ll.lab_id=l.id WHERE ll.researcher_id=?",
            (person["id"],),
        )
    ]
    context = " ".join(
        str(value or "")
        for value in [
            person.get("position"),
            person.get("background"),
            *[lab.get(key) for lab in labs for key in ("research_title", "summary")],
        ]
    )
    return {"listings": listings, "institutions": institutions, "labs": labs, "text": context}


STOP = set(
    """about after also among analysis approach based biological biology centre center cell cells
    college department disease during early first general group human institute laboratory member
    genetic genetics genomic genomics genome genomes
    model models molecular organism other paper professor project publication research result role
    school science scientific scientist selected should specific study studies system systems their
    these this through training understanding university
    using various which while within would""".split()
)


def features(text):
    words = re.findall(r"[a-z]{4,}", (text or "").lower())
    return {word[:6] for word in words if word not in STOP}


def candidate_signals(author, context, profile_text):
    institutions = (author.get("last_known_institutions") or []) + [
        x.get("institution") for x in (author.get("affiliations") or [])
    ]
    names = sorted({i.get("display_name") for i in institutions if i and i.get("display_name")})
    own = {normalized(n) for n in context.get("institutions", [])}
    matched = [n for n in names if normalized(n) in own]
    biography = [
        n
        for n in names
        if len(normalized(n)) >= 12
        and normalized(n) in normalized(profile_text)
        and normalized(n) not in own
    ]
    topics = " ".join(
        t.get("display_name", "") + " " + (t.get("subfield") or {}).get("display_name", "")
        for t in (author.get("topics") or [])[:15]
    )
    return {
        "institution_matches": matched,
        "biography_institution_matches": biography,
        "topic_features": features(topics),
        "orcid": primary_orcid(author),
    }


def rank_candidates(candidates, context, profile_text):
    target = features(context.get("text", "") + " " + profile_text)
    titles = features(" ".join(lab.get("research_title") or "" for lab in context.get("labs", [])))
    signals = [candidate_signals(a, context, profile_text) for a in candidates]
    frequencies = Counter(f for s in signals for f in s["topic_features"])
    size = len(signals)
    rows = []
    for author, signal in zip(candidates, signals, strict=True):
        topic_features = signal.pop("topic_features")
        overlap = target & topic_features
        title_overlap = titles & topic_features
        weighted = sum(1 + math.log((size + 1) / (frequencies[f] + 1)) for f in overlap)
        # A reviewed research topic is more specific than incidental biography vocabulary.
        weighted += 3 * sum(1 + math.log((size + 1) / (frequencies[f] + 1)) for f in title_overlap)
        rows.append(
            {
                "id": author["id"].rstrip("/").rsplit("/", 1)[-1],
                **signal,
                "topic_matches": sorted(overlap),
                "research_title_matches": sorted(title_overlap),
                "topic_score": round(weighted, 4),
            }
        )
    return sorted(rows, key=lambda r: (-r["topic_score"], r["id"]))


def choose_context_match(candidates, context, profile_text):
    """Positive affiliation evidence helps; its absence is never a rejection rule."""
    ranked = rank_candidates(candidates, context, profile_text)
    if not context.get("listings"):
        return None, None, ranked
    if len(ranked) == 1 and ranked[0]["orcid"]:
        return ranked[0]["id"], "unique_name_reviewed_directory", ranked
    if ranked:
        best = ranked[0]
        second = ranked[1]["topic_score"] if len(ranked) > 1 else 0
        if (
            best["orcid"]
            and len(best["topic_matches"]) >= 3
            and best["topic_score"] >= second + 2
            and best["topic_score"] >= 1.5 * second
        ):
            return best["id"], "directory_research_context", ranked
    supported = [
        r
        for r in ranked
        if r["orcid"] and (r["institution_matches"] or r["biography_institution_matches"])
    ]
    if len(supported) == 1:
        chosen = supported[0]
        if len(chosen["biography_institution_matches"]) >= 2:
            return chosen["id"], "directory_career_context", ranked
        # Do not override compelling scientific evidence for a different author.
        rival = ranked[0] if ranked else chosen
        if rival["id"] == chosen["id"] or rival["topic_score"] < chosen["topic_score"] + 2:
            return chosen["id"], "directory_positive_affiliation", ranked
    return None, None, ranked
