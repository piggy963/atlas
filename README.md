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

Tests use temporary databases, synthetic HTML and seven cached Genetics/lab profile fixtures, with mocked HTTP where needed. The cached fixtures retain source URLs, observation dates and hashes in their sources.json manifest. They cover idempotency, historical replay, incomplete and failed runs, rollback, pagination, identity review, export exclusions, configuration validation, and foreign-key integrity.

## Next implementation steps

1. Compare Genetics records against the independently curated reference dataset when available.
2. Evaluate profile extraction and reconciliation before expanding their evidence policies.
3. Implement OpenAlex identity resolution and Europe PMC publication enrichment.
4. Add evidence-backed topic/method extraction and student recruitment collection.
5. Add Biochemistry and LMB adapters, then expand the institutional scope inventory.
6. Add coverage metrics, institution exports, backups, and scheduled refreshes after local validation.

[config/scope.toml](config/scope.toml) is a planning inventory, not a complete Cambridge census or an executable source registry. [config/vocabulary.toml](config/vocabulary.toml) seeds four illustrative terms; classification is not yet implemented. External IDs and ontology mappings are deliberately unset until verified.

The architecture draws on [JoinALab's collector SOP](https://github.com/EricXu-0805/opportunity-filter-engine/blob/main/docs/collector_sop.md), especially shared engines and source-specific configuration, while using a separate canonical lab/researcher model. No JoinALab implementation code or dataset is vendored.
