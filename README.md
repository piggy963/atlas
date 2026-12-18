# Atlas lab finder data pipeline

Atlas collects evidence-backed life sciences lab and PI candidates. The initial target is Cambridge, with Genetics as the first configured pilot. This repository contains the database and local collection workflows; it has no frontend.

## Setup

Requires Python 3.11 or newer. From the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/atlas init
.venv/bin/atlas report
```

`init` applies ordered SQL migrations, registers institutions and sources, and seeds the starter vocabulary. It can be rerun safely. The local SQLite database is `data/atlas.sqlite`; database files and response caches are gitignored. Use `atlas --db PATH ...` for a separate database. Global flags precede the subcommand.

## Institution configurations

The reviewed multi-institution registry is [config/institutions.toml](config/institutions.toml). It includes the legacy Genetics registry plus version-two [Biochemistry](config/institutions/biochemistry.toml) and [LMB](config/institutions/lmb.toml) definitions. The default registry remains Genetics-only for compatibility.

```bash
.venv/bin/atlas --config config/institutions.toml config validate
.venv/bin/atlas --config config/institutions.toml source inspect \
  --source mrc-lmb-leaders --html tests/fixtures/institutions/lmb-directory.html
.venv/bin/atlas --config config/institutions.toml collect --organization mrc-lmb
.venv/bin/atlas report --organization mrc-lmb
.venv/bin/atlas export --organization mrc-lmb --output data/exports/lmb.json
```

Validation and directory inspection never open or migrate a database. `collect` performs directory discovery, initial reconciliation, bounded enrichment, final reconciliation and a scoped report. It returns exit code 2 when collection or completeness remains partial. Use `--include-children` to explicitly collect/report/export configured child units; organisational parenthood does not itself establish a person's or lab's membership.

Routine static HTML institutions are configured with selectors and explicit field meanings; the core engine has no institution-domain branches. JSON/API and JavaScript-rendered directories are not supported. See the [processing guide](docs/processing.md#adding-an-institution) for onboarding and compatibility details.

## Discover candidates

The two configured sources are the Genetics research-group table and filtered group-leader people directory. Parsers were developed against the public markup inspected on 9 December 2026. The people filter's classification value `14` is labelled Group Leaders in the directory; current roster completeness still needs evaluation.

Replay a saved UTF-8 page, using its original capture time:

```bash
.venv/bin/atlas discover labs --source cambridge-genetics-labs \
  --html /absolute/path/to/groups.html --observed-at 2026-12-09T00:00:00Z
.venv/bin/atlas discover pis --source cambridge-genetics-pis \
  --html /absolute/path/to/people.html --observed-at 2026-12-09T00:00:00Z
.venv/bin/atlas reviews
```

Synthetic parser fixtures live in [tests/fixtures](tests/fixtures). Replaying the lab fixture with the production configuration correctly reports a partial run: two synthetic rows are below the configured ten-record minimum. Fixtures are not a reference dataset of real labs.

The Genetics sources are enabled for the requested local prototype collection. Run:

```bash
.venv/bin/atlas discover labs --source cambridge-genetics-labs
.venv/bin/atlas discover pis --source cambridge-genetics-pis
```

The fetcher checks robots rules, restricts directory requests and redirects to configured HTTPS hosts, throttles requests, retries transient failures, and caches response bodies by hash. It never follows lab/profile links during directory discovery. External and staging-domain links are retained as candidate evidence for review. Access review is a configuration prerequisite, not a claim that robots rules alone establish permission or redistribution rights.

Live fetching respects the source's enable/access flags and robots policy. Replay runs and reused cache entries do not update a source's live-success timestamp. A one-page replay with an unread next page is partial. The CLI exits `0` for success, `2` for partial/blocked/failed collection, and `1` for configuration or local I/O errors. Run reports preserve the reason.

## Collect research descriptions

```bash
.venv/bin/atlas enrich --source cambridge-genetics-labs --limit 33
.venv/bin/atlas reconcile --organization cambridge-genetics
.venv/bin/atlas report
```

Lab enrichment follows relevant public external links with a six-page, two-link-depth budget per lab. It accepts varied research headings and uses local prose selection when headings are absent. Summaries combine distinct source passages with paragraph-level provenance, capped at three paragraphs/6,000 characters per source and 20,000 characters overall. Reports distinguish successful page retrieval from complete lab research information. See the [processing guide](docs/processing.md) for evidence and request policies.

## Review identities

Discovery creates candidates, source assertions and review items. The separate reconciliation stage creates canonical identities, selects fields and resolves clear leadership relationships. Run `atlas reconcile --organization cambridge-genetics` after collecting both directories. The [processing guide](docs/processing.md) explains the policy, scoped exclusions, persistent aliases, overrides and explicit duplicate merges.

After checking the official sources, confirm an identity:

```bash
.venv/bin/atlas accept CANDIDATE_UUID --reason "Checked official group page and identity"
```

To associate another source candidate with an existing canonical identity:

```bash
.venv/bin/atlas accept CANDIDATE_UUID --entity-id EXISTING_ENTITY_UUID \
  --reason "Reviewed both source profiles and confirmed they describe the same group"
```

Acceptance verifies identity only. It does not confirm current activity, recruitment availability, affiliations, or that a named researcher leads a group. Canonical IDs are assigned once; source-local URL/name keys are only import mappings. Name changes on a stable URL preserve the candidate ID. URL changes and names without URLs can create new candidates and require reviewed linking. No fuzzy matching is enabled.

Repeated unchanged imports do not reopen resolved identity reviews. Changed payloads can reopen review; reconciliation resolves cases covered by existing identity rules. Re-accepting an existing mapping records an identity reaffirmation without overwriting fields. Manual field corrections use `atlas field-set`; reviewed aliases and exclusions use `atlas rule-add`. These decisions survive subsequent collection and reconciliation.

## Database and evidence

See [docs/database.md](docs/database.md) for table groups and invariants. The schema includes organisations, dated affiliations and leadership, publications and author-level attribution, scientific terms, programmes, recruitment policies, opportunities, contacts, evidence assertions, collection history, and review decisions.

Versioned SQL migrations use SQLite's standard-library driver and transactions. This keeps the initial single-writer local pipeline small; SQLAlchemy and Alembic from the proposed plan are not installed. Add a new numbered migration for future changes; do not edit an already-applied migration. Canonical IDs and evidence relationships are independent of the database access library.

```bash
.venv/bin/atlas export
```

The public export contains accepted lab identities, research titles/descriptions where extracted, activity status, source links and the evidence type behind selected fields. It excludes scoped-out labs, candidates, raw pages, excerpts, internal decisions and local paths. A database without accepted identities exports an empty lab list. Export uses atomic file replacement. Institution-sharded exports remain future work.

## Tests and checks

```bash
.venv/bin/python -m pytest
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

Tests use temporary databases, synthetic layouts, seven cached Genetics/lab profiles and reviewed Biochemistry/LMB directory and profile fixtures, with mocked HTTP where needed. The cached fixtures retain source URLs, observation dates and hashes in their sources.json manifest. They cover idempotency, historical replay, incomplete and failed runs, rollback, pagination, identity review, export exclusions, configuration validation, and foreign-key integrity.

## Next implementation steps

1. Review scoped coverage and unresolved identity/activity cases for each configured institution.
2. Expand profile validation beyond the ten reviewed profiles per new institution before claiming full enrichment coverage.
3. Resolve publication identity reviews and expand coverage beyond verified Genetics leaders.
4. Add evidence-backed topic/method extraction and student recruitment collection.
5. Add Biochemistry and LMB adapters, then expand the institutional scope inventory.
6. Add coverage metrics, institution exports, backups, and scheduled refreshes after local validation.

[config/scope.toml](config/scope.toml) is a planning inventory, not a complete Cambridge census or an executable source registry. [config/vocabulary.toml](config/vocabulary.toml) seeds four illustrative terms; lab classification is not yet implemented. External IDs are populated only after verification; ontology mappings remain unset.

The architecture draws on [JoinALab's collector SOP](https://github.com/EricXu-0805/opportunity-filter-engine/blob/main/docs/collector_sop.md), especially shared engines and source-specific configuration, while using a separate canonical lab/researcher model. No JoinALab implementation code or dataset is vendored.

## Recent publications

Publications live separately in `data/publications.sqlite`. Atlas researcher UUIDs are mirrored
there and linked through authorships; directory collection never creates publication records.
Set `OPENALEX_API_KEY` in the root `.env` (existing environment variables take precedence).
Install updated dependencies with `pip install -e '.[dev]'`. Operational limits and cache lifetimes
are in `config/publications.toml`.

To inspect proposed identities without changing either database, run:

```bash
atlas publications inspect-identities --organization cambridge-genetics \
  --cache-dir /tmp/atlas-identity-cache \
  --benchmark 'tests/Genetics_reference_templates (1).xlsm' \
  --output data/exports/identity-inspection.json
```

Identity traversal defaults to four pages, three links deep; reviewed configuration can raise
it to six pages. ORCID links embedded in other URLs and alternate ORCIDs are supported. Directory
membership establishes placement; ambiguous names still require distinguishing identity evidence.
The following commands persist accepted identities or collected publications:

```bash
atlas publications resolve-identities --organization cambridge-genetics \
  --benchmark 'tests/Genetics_reference_templates (1).xlsm' \
  --output data/exports/publication-identities.json
atlas publications reviews --organization cambridge-genetics
atlas publications collect --organization cambridge-genetics
atlas publications report --organization cambridge-genetics
atlas publications export --organization cambridge-genetics \
  --output data/exports/publications.json
```

Identity discovery examines all scoped researcher records; publication collection targets scoped
lab leaders with accepted identities. It searches up to 50 recent articles/reviews and selects at
most five with sourced text abstracts, including paywalled papers with public abstracts. Abstracts
come from OpenAlex, exact-identifier Europe PMC retrieval, then up to three associated HTML landing
pages. Missing annotations remain empty. PDFs, browser rendering and inferred lab attribution are
not included.

Use `--researcher UUID` or `--limit 3` for a pilot, `--publications-db PATH` for another database,
`--offline` for zero-network cache replay, and `--refresh` to revalidate cached material. API
responses and HTML bodies are content-addressed under `data/cache/publications`. Daily quota
exhaustion and host cooldowns are resumable. Successful data survives failed refreshes.

The reference workbook is read only after independent discovery. Missing/conflicting identifiers
block that leader's publications. To resolve a reviewed identity explicitly:

```bash
atlas publications identity-review --review-id 123 --author A1234567890 \
  --orcid 0000-0000-0000-0000 --reason 'Describe the independent identity evidence'
```

Supply a real validated ORCID or omit `--orcid`; the example ORCID is a placeholder. Review
acceptance is durable and records the reason; it can explicitly resolve a benchmark discrepancy.
Conflicting existing verified Atlas identifiers must be corrected separately before acceptance.

See [publication collection](docs/publications.md) for schema, evidence and failure semantics.

## Local demonstration frontend

The dependency-free static demo displays the collected Genetics labs and directory researchers,
research summaries with source links, PI identifiers and contact routes, and up to five currently
selected publications per PI. Paper details include abstracts, journals, dates, access links,
topics, keywords and MeSH annotations. Filter by topic or MeSH term, combine the filters, or search
names and research text. The separate project-plan page renders `Planning.md` and offers its
original Markdown for download.

```bash
.venv/bin/python scripts/build_demo.py
.venv/bin/python -m http.server 8765 --bind 127.0.0.1 --directory web
```

Open <http://127.0.0.1:8765>. Alternatively run the **Atlas: demo** VS Code task. The builder opens
both SQLite databases in read-only mode, makes no network requests, and writes only `web/data/`.
Rerun it after updating collected data or `Planning.md`. Serve only the `web` directory, which
contains a public-data snapshot; the database files and `.env` are not served. No API key or build
tool is needed to browse the demo.

Current coverage is 33 labs, 39 directory researchers, 31 lab summaries, and five papers for each
of eight lab leaders (39 unique papers; 40 PI–paper links). Uncollected papers and tags are labelled
as missing. Six directory researchers have no assigned Genetics lab and are shown separately in
the Researchers view. Tags are publication annotations surfaced through authorship, rather than
inferred lab classifications. Read-only identity-discovery results are labelled separately from
identifiers accepted into the main database. If the optional identity CSV is absent, only canonical
database identifiers are shown.
