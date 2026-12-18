# Publication collection

The publication subsystem is separate from directory discovery/enrichment. Its migrations are
packaged under `publication_migrations`; its CLI dispatch happens before Atlas connection and
migration, so reports, exports and collection never migrate the main database. Only identity
resolution/review writes accepted external identifiers to Atlas. Back up Atlas before initial
live identity resolution.

## Identity and selection

`resolve-identities` reads up to four content pages (configurable to six), at most three
links deep. It starts from official profiles, already confirmed lab websites and reviewed
supplementary profiles. It follows relevant external lab/profile links before institutional
navigation, deduplicates redirects, and excludes social sites and downloads. Failed pages consume
a bounded attempt budget; requests retain robots, caching, public-destination and cooldown checks.

ORCIDs are checksum-validated after URL decoding and Unicode separator normalization. Direct URLs,
third-party `AUTHORID`/ORCID query links, compact labelled IDs, plain-text labels and matching Person
JSON-LD are supported. Publication-list identifiers belonging to other authors remain excluded.
OpenAlex primary and `observed_orcids` values are treated as aliases of the same author; distinct
same-name author IDs remain conflicting evidence.

A reviewed directory listing establishes current placement, so missing OpenAlex affiliations are
not a rejection condition. A unique name-compatible author with a valid ORCID can match a reviewed
directory record. Ambiguous names require explicit identifiers, exact publication DOIs, or a
clearly distinguished research/career context. Exact DOI checks are batched across candidates.
Research matching records topic/subfield overlaps, weights explicit research titles, suppresses
broad biological vocabulary, and requires a score margin. Career comparisons use independently
named previous institutions. Positive affiliations help discriminate, while their absence does
not penalize a newly appointed researcher. Publication counts never decide identity.

`identity_sources` in `config/publications.toml` supplies reviewed supplementary profile URLs,
name variants and explanations for abbreviated/outdated directory entries. The two current
entries were checked independently against [Ben Hall's official UCL profile](https://profiles.ucl.ac.uk/33570)
and [Matthew Castle's public ORCID employment record](https://orcid.org/0000-0002-9439-552X),
not the reference workbook. This is explicit source configuration, not a core institution/name
branch or a database mutation. Conflicting existing verified/disputed mappings remain protected.

A supplied `--benchmark` workbook is opened only after discovery. The OOXML reader does not run
macros and the workbook hash is checked. Every reference row is compared for both identifiers;
missing/conflicting identities are blocked. A human `identity-review` decision can explicitly
resolve a discrepancy and persists its evidence and explanation. Reruns preserve that decision.

`collect` targets distinct lab leaders, including an optional organization or researcher filter.
It requests the newest 50 articles/reviews from OpenAlex, excludes missing/future dates, orders
date and OpenAlex ID descending, excludes submitted-only preprints even when labelled articles,
and stops after five obtainable abstracts. Selection is based on
public abstract availability, not full-text OA status. Both access status and full-text links are
stored so callers can filter full-text availability separately. Large truncated bylines trigger a
single-work lookup before confirming authorship.

The pipeline reconstructs an OpenAlex abstract first, then uses an exact PMID/PMCID/DOI Europe PMC
core record with matching title, then tries three distinct associated HTML landing pages. It
checks page DOI/title before accepting scholarly metadata, article JSON-LD or a labelled abstract
section. Structured section labels are retained. Short (<25 words), truncated, excessively long
(>30,000 characters), access-notice and unrelated text are rejected. No abstract is generated.

## Read-only identity inspection

```bash
atlas publications inspect-identities --organization cambridge-genetics \
  --cache-dir /tmp/atlas-identity-cache \
  --benchmark 'tests/Genetics_reference_templates (1).xlsm' \
  --output data/exports/identity-inspection.json
```

This command opens Atlas with `mode=ro` and `query_only`, never opens the publication database,
and independently discovers IDs without using stored verified identifiers as answers. The
workbook is read only after discovery. It reports both identifiers, decision methods, candidate
checks, source URLs, crawl limits and explicit unresolved reasons. `--offline` replays cached
responses without networking. Cache and optional report files may be written; use a scratch
`--cache-dir` to isolate validation. No identifiers, observations, reviews or runs are persisted
in either database.

## Database and evidence

- `researcher_refs` mirrors canonical Atlas UUIDs, source database path, author identifiers,
  identity evidence and benchmark state. Every write operation validates reference existence.
- `publications` contains one canonical work, identifiers, bibliographic/access data and its
  selected text abstract. OpenAlex IDs and normalized DOIs are unique; contradictory mappings
  create reviews.
- `authorships` joins a work to matched Atlas researchers, storing byline index separately from
  the first/middle/last designation, corresponding-author status and source affiliation strings.
- `terms` and `publication_terms` preserve topic/keyword/MeSH namespaces, IDs, labels, scores,
  qualifiers and source attributes. MeSH terms are not invented when upstream records lack them.
- `locations` stores HTML/PDF/full-text URLs, reported OA status and available licences.
- `abstract_observations` retains text, source URL, extraction method, content hash, retrieval
  timestamp and additional Europe PMC annotations. Raw API bylines remain in the response cache.
- `identity_observations`, `reviews`, `runs` and `attempts` record decisions and failures.
- `selections` and `current_publications` expose at most five current publications per PI.
  Displaced works and historical authorships remain stored.

SQLite cannot enforce cross-file foreign keys. `researcher_refs` is the local FK target; source
UUID existence and database path are checked when synchronizing. A missing/merged researcher
requires an explicit redirect reconciliation before continuing. The existing Atlas publication
tables are unused and untouched; no lab-publication attribution is inferred here.

## Caching and requests

Credentials are read with python-dotenv from root `.env`, overridden by process environment.
Only bearer headers carry the OpenAlex key. Cache indices exclude credentials and fragments,
normalize query ordering and retain raw responses by SHA-256. Never include `.env` in an export.

Author/work records are fresh for 30 days, work lists for seven days, failures for 24 hours and
robots policies for one day. Abstract observations remain replayable indefinitely. `--offline`
does not resolve hosts or issue requests; cache misses are explicit. `--refresh` requests fresh
responses while preserving older successful bodies and abstracts on failure. Host cooldowns are
shared across runs; `--refresh` does not override them.

APIs run at one request per second; HTML hosts at three seconds or a stricter robots interval.
Redirects are checked individually for public destinations; cross-host API redirects are refused.
Requests use 20-second timeouts, a 2 MiB decoded HTML/robots body limit, a 16 MiB API JSON
limit and up to three transient attempts.
PDF bodies are not accepted by the HTML scraper. API quota exhaustion is recorded as a cooldown
rather than retried in a loop.

Reports separate accepted identities, benchmark discrepancies, current selections, open reviews
and database integrity. Run summaries include cache hits and request counts. Per-work attempts
explain date/type exclusions, missing abstracts, unconfirmed bylines and source failures.
