# Genetics collection and reconciliation

The Genetics group directory defines provisional department lab scope. People-directory membership alone does not establish a Genetics lab. The six scope exclusions supplied by the project owner are in [review_rules.toml](../config/review_rules.toml). Those researchers remain discoverable without receiving Genetics membership.

## Workflow

```bash
.venv/bin/atlas discover labs --source cambridge-genetics-labs
.venv/bin/atlas discover pis --source cambridge-genetics-pis
.venv/bin/atlas enrich --source cambridge-genetics-labs --limit 10
.venv/bin/atlas enrich --source cambridge-genetics-pis --limit 10
.venv/bin/atlas reconcile --organization cambridge-genetics
.venv/bin/atlas report
.venv/bin/atlas reviews
```

Enrichment defaults to ten labs/profiles, choosing the least recently checked candidates. Lab enrichment visits up to six content pages per lab, at most two links deep, including external and staging hosts. A lab without a URL uses its confirmed leader’s profile to discover a lab website or a lab-specific research passage. Failures preserve previous fields and open review. Reconciliation remains separate; it assembles canonical summaries from collected passages. No scheduler is installed.

## Identity and scope rules

Existing source mappings preserve canonical IDs. Authoritative identity URLs can connect same-kind candidates; researcher identities may be reused across organisations. A shared external website is not an identity URL unless the reviewed mapping explicitly designates it. Cross-organisation name-only matches open duplicate review instead of merging. Names alone never merge canonical identities. Name normalisation removes honorifics, whitespace and punctuation while preserving letters and diacritics.

A lab’s listed leaders resolve through paired source record keys, explicit identity URLs, unique scoped name matches or persistent manual aliases. Nicknames are not automatically expanded. Ambiguous identities, conflicting rules and changed leadership go to review. A reviewed authoritative lab directory or group-leader roster establishes provisional organisational lab membership; a researcher receives membership through resolved leadership. General people and affiliate sources never create labs automatically. Multiple explicitly listed leaders are supported, with changed leadership sets queued for review. An exclusion affects only the specified department, not the person's existence or other affiliations. An exclusion contradicting explicit leadership opens review rather than silently winning.

Automatic decisions record their policy version and `method=automatic`. Applied human rules and merges record `method=manual` and their reasons/rule IDs. Canonical `verified` status means the identity passed this policy or manual acceptance; it does not mean it passed the forthcoming gold-standard evaluation.

## Remembering manual decisions

Find a researcher ID:

```bash
.venv/bin/atlas entities --organization cambridge-genetics --kind researcher --name Ashraf
```

After confirming an alias, use the returned UUID:

```bash
.venv/bin/atlas rule-add --organization cambridge-genetics --kind researcher \
  --action alias --match-type name --value 'Ash Zarkan' \
  --target-entity RESEARCHER_UUID --reason 'Describe the evidence checked'
.venv/bin/atlas reconcile --organization cambridge-genetics
```

The decision survives future collections and process restarts. It resolves the same leadership ambiguity after reconciliation, while retaining checks for genuine conflicts. Use `--action exclude` without a target for a department exclusion. Use `--match-type url` to bind a rule to a specific profile. List rules with `atlas rules --organization cambridge-genetics`; disable a rule with `atlas rule-disable RULE_UUID`. Disabled configured rules are not silently re-enabled.

If two canonical identities already exist, explicitly merge the reviewed duplicate:

```bash
.venv/bin/atlas merge --from-id DUPLICATE_UUID --into-id RETAINED_UUID \
  --organization cambridge-genetics --reason 'Describe the evidence checked'
```

The merge retains an old-ID redirect, remaps candidates and rules, carries missing fields and implemented relationships forward, and preserves historical assertions. Existing target fields win. Conflicting ORCIDs and dependencies belonging to future enrichment workflows are rejected. Locally added rules, merges and overrides live in SQLite: back up the database alongside its cache. The checked-in TOML seeds user decisions, not an independent test reference.

## Field evidence

| Field | Allowed source |
| --- | --- |
| Research title | Directory research-title cell, stored separately from lab name |
| Lab name | Main profile heading explicitly naming a group, lab or laboratory |
| Provisional display label | Listed leader plus “group”, marked inferred |
| Researcher name / position | Named people card or identity-matching profile heading |
| Lab research description | Research/Research Interests/Our Research/Research Summary/Research Overview labels, including punctuation and non-heading markup; otherwise bounded research prose with lab context, marked fallback |
| Researcher background | Labelled About or Biography section on an identity-matching profile |
| Email | One unambiguous mailbox in a profile contact link or labelled Email passage; shared/hidden addresses ignored |
| Department membership | In-scope group listing or resolved leadership |
| Human correction | Explicit value and recorded review reason |

Every selected field points to an assertion with its value, evidence type, rule version and observation date. Summary passages each retain their supporting fetch and excerpt. The combined summary is an explicitly derived assembly linking those assertions; it is not attributed to a single page. Selection priority is manual correction (100), explicit profile (30), directory (20), then inferred display label (10). At equal priority, newer evidence from the same source may update a field. Conflicting equally ranked sources retain the existing value and open review. Empty/failed extraction never erases a field. Observation dates do not establish employment dates. Contact routes retain their own assertions. Methods, recruitment, funding and availability are not inferred from prose.

```bash
.venv/bin/atlas details ENTITY_UUID
.venv/bin/atlas field-set --entity ENTITY_UUID --field name --value 'Official Group Name' \
  --reason 'Describe the evidence checked'
```

## Request policy and validation

The Genetics robots file checked on 13 December 2026 allows the relevant paths and publishes no crawl delay. The client imposes a three-second host interval across commands sharing the cache; robots rules can increase it. Pages and robots policies are cached for 24 hours. Cached pages preserve their original observation times. A 429 stops requests to that host and records a cooldown of at least five minutes, respecting a longer Retry-After; transient server failures have at most three attempts. Directory discovery remains host-restricted. Lab enrichment accepts public HTTP/HTTPS destinations and redirects, checks public DNS addresses, and prioritises explicit lab website links followed by research/projects/about links. Social media, publication databases, downloads and unrelated navigation are filtered out. Host cooldowns do not prevent collection from other hosts. Use one local writer.

Synthetic tests exercise repeated processing, durable aliases, scope exclusions, ambiguous names, overrides, conflicts, leadership changes, profile extraction, merges, failures, caching, rate limits and redirects. Live collection demonstrates execution on current pages. The independent Genetics reference workbook is evaluated using `scripts/evaluate_genetics_reference.py`; its expected answers are never populated from collector outputs. Useful reference fields include reference ID, official lab name, research title, leaders/aliases, source URLs, department inclusion and expected relationships. Keep the six excluded people as negative cases.

## Description limits, provenance and completeness

Each source contributes at most three paragraphs or 6,000 characters, whichever comes first, with sentence-boundary truncation where possible. Related list items form one paragraph block. The combined summary is capped at 20,000 characters. Exact and near-duplicate passages are suppressed; additional sources contribute only distinct text. Extraction quotes source text and uses local heuristics, with no model API.

`description_observations` retains per-fetch paragraphs and extraction methods. Reconciliation chooses the latest nonempty observation for each source, preserving source order and older content on failed/empty extraction, then rebuilds `summary_passages` and the summary string. Existing selected summaries are retained as legacy source observations. Manual summary overrides take precedence. Repeating a run does not append repeated paragraphs.

Use `atlas enrich --source cambridge-genetics-labs --candidate CANDIDATE_UUID` to recheck one lab without recrawling the roster.

`atlas enrich` reports pages fetched separately from labs with extracted description and title evidence. It returns exit code 2 for incomplete labs. `atlas report` includes canonical `lab_completeness`, including missing fields and collection reasons. Fallback-assisted completion is identified separately. A name or email alone does not count as successful lab enrichment.

`atlas details ENTITY_UUID` returns an object containing `fields`, `summary_passages` and `contacts`. Exports include paragraph source URLs, extraction method and observation time. Contacts prefer collected email for the lab or confirmed leader; otherwise they expose the existing main website as `kind: website`. The stored main website is unchanged.

Reviewed description observations can be excluded through an audited `exclude_description` processing decision referencing their fetch and parser version. Raw observations remain available; excluded passages are not assembled.

## Adding an institution

Use version-two institution TOML files, included by a registry using `include = ['sources.toml', 'institutions/example.toml']`. Included organisations and sources are combined and checked for duplicate IDs, missing references and include/organisation cycles. Shared parent organisations must be declared once. Organisation hierarchy is independent of membership and leadership.

Each source defines:

- `kind`: existing CLI category (`labs` or `pis`); it does not determine HTML layout or every emitted entity type.
- `parser = 'html_records'`, a repeated `row_selector`, optional `excluded_row_selector`, and `authority`: `lab_directory`, `group_leaders`, `people` or `affiliates`.
- `allowed_hosts`, `allowed_paths`, seed `url`, optional reviewed `pages`, optional `next_selector`, and `max_pages` for directory traversal. Profile enrichment retains separate public-URL checking and bounded external traversal.
- One or more `records` mappings with `kind`, `label_field`, optional `url_field`, `key_field` and `identity_url_field`. A group-leader row can emit both entity types and an explicit link. A general people/affiliate source cannot emit labs.
- Field mappings use CSS `selector` (`:scope` means the whole record), optional `attribute` such as `href`, `required`, `multiple` or a reviewed constant `value`. Names, research titles, roles and URLs are mapped explicitly. The label remains a display label, never an automatic research title. Canonical fields include `lab_name`, `researcher_name`, `research_title`, `website`, `official_profile`, `position`, `research_description`, `leader_names` and `leader_urls`.

Prefer a stable source identifier or unique official profile URL for keys. Version-two keys include entity kind, so a lab and researcher can share a profile URL. If rows share a non-unique external website, configure a separate stable `key_field` and do not designate that website as `identity_url_field`. Lists of leader names and URLs are paired in document order; a reviewed group-leader source also binds the researcher records emitted by the same row. Names alone never merge canonical entities across organisations.

`profile` configures `role` (`institutional_group`, `researcher`, `lab_website`), `content_selector`, `identity_selector`, `research_selector`, research/stop labels, `field_mappings`, `lab_link_selector`, `exclude_paths`, and reviewed dedicated `lab_site_hosts`. Profile headers within main/article content retain their identity heading. Dedicated sites may expose research/about links in navigation; shared institutional pages do not inherit that broad trust. Explicit lab-site links establish a bounded traversal route, not institutional membership. Institution pages need lab/person context before descriptions are accepted.

Optional `exclude_text_patterns` omit non-research passages; `review_patterns` flag status/scope notices for human review. These must be valid regular expressions. LMB uses them for future-arrival and memorial notices: no active/inactive status is inferred. Current activity remains unknown.

`crawl` supports `max_pages` (6), `max_depth` (2), `max_paragraphs` (3), `source_chars` (6000), and `aggregate_chars` (20000). Defaults are shown in parentheses. The most restrictive aggregate cap applies when several source configurations map to one lab. Failed/empty collection preserves older nonempty observations; manual overrides retain priority. A genuine research title/topic and a summary are required for completion, even when an institution has no title in its directory.

Before enabling a source, inspect its raw static HTML and robots/access conditions. Run `config validate` and `source inspect`; confirm every listing row is accepted, explicitly excluded, or reported with missing mappings. A zero-row result is actionable unsupported-layout/selector feedback, not evidence of an empty institution. Browser rendering and APIs are deferred.

Capture dated fixtures with source URLs and hashes. Check ten representative profiles, or all if fewer; include unusual headings, external sites and uncertain status. Compare source text with independently reviewed expectations. The Biochemistry Faculty subsection currently accounts for 40 rows: 37 group entries and three excluded honorary/facility/emeritus sections. LMB accounts for 54 listed groups. These are captured directory counts, not independent institutional censuses.

## Generic reference evaluation and reports

`atlas report --organization ID` and `atlas export --organization ID` select that organisation's mappings and scope. `--include-children` includes configured descendants; LMB remains independent of the University of Cambridge. Reports distinguish configured sources, field completeness, unresolved relationships and request outcomes. Global integrity checks always cover the entire database.

The generic read-only evaluator accepts JSON containing `organization_id`, `labs` and/or `researchers`. Each expected record has `name`, optional `url`, optional `fields` and a `contains` list naming fields tested for text containment. URL identity is tried before unique normalised name. Blank reference values are unevaluated. A mismatch is reported rather than imported.

```bash
.venv/bin/atlas --db data/institution-validation.sqlite evaluate \
  --reference tests/fixtures/institutions/lmb-reference.json
```

The Genetics workbook evaluator remains a benchmark adapter with its own exclusions, workbook parsing and reviewed URL correspondences; it shares comparison normalisation with the generic evaluator. Institution-specific expected answers do not enter runtime extraction.

Version-one table/card configurations remain supported through the legacy adapter, retaining existing source keys and candidate UUIDs. Historical assertions and policy labels are retained. New decisions use `institution-evidence-v2` and link an immutable effective configuration snapshot. Migration 004 adds leadership observations, configuration snapshots and decision/configuration links without rewriting historical data.
