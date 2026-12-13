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

Enrichment defaults to ten profiles, choosing the least recently checked candidates. Missing URLs and external/staging hosts are skipped. Failures preserve previous fields and open review. Reconciliation runs separately after collection, enrichment, and review-rule changes; no scheduler is installed.

## Identity and scope rules

Existing source mappings preserve canonical IDs. Within one organisation and entity kind, the same official profile/group URL can connect candidates. Names alone never merge canonical identities. Name normalisation removes honorifics, whitespace and punctuation while preserving letters and diacritics.

A lab's explicitly listed leader links to a uniquely matching researcher in the same organisation, or to a target specified by a manual alias. Nicknames are not automatically expanded. Ambiguous identities, conflicting rules and changed leadership go to review. The group listing establishes provisional lab membership; a researcher receives department membership through resolved leadership. An exclusion affects only the specified department, not the person's existence or other affiliations. An exclusion contradicting explicit leadership opens review rather than silently winning.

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
| Research description / background | Labelled Research, Research Interests, About or Biography section within main content |
| Email | One unambiguous mailbox in a profile contact link or labelled Email passage; shared/hidden addresses ignored |
| Department membership | In-scope group listing or resolved leadership |
| Human correction | Explicit value and recorded review reason |

Every selected field points to an assertion with its value, evidence type, rule version, observation date and supporting page/excerpt. Selection priority is manual correction (100), explicit profile (30), directory (20), then inferred display label (10). At equal priority, newer evidence from the same source may update a field. Conflicting equally ranked sources retain the existing value and open review. Empty/failed extraction never erases a field. Observation dates do not establish employment dates. Contact routes retain their own assertions. Methods, recruitment, funding and availability are not inferred from prose.

```bash
.venv/bin/atlas details ENTITY_UUID
.venv/bin/atlas field-set --entity ENTITY_UUID --field name --value 'Official Group Name' \
  --reason 'Describe the evidence checked'
```

## Request policy and validation

The Genetics robots file checked on 13 December 2026 allows the relevant paths and publishes no crawl delay. The client imposes a three-second host interval across commands sharing the cache; robots rules can increase it. Pages and robots policies are cached for 24 hours. Cached pages preserve their original observation times. A 429 stops collection and records a cooldown of at least five minutes, respecting a longer Retry-After; transient server failures have at most three attempts. No external hosts, images or publications are recursively crawled. Use one local writer.

Synthetic tests exercise repeated processing, durable aliases, scope exclusions, ambiguous names, overrides, conflicts, leadership changes, profile extraction, merges, failures, caching, rate limits and redirects. Live collection demonstrates execution on current pages. Accuracy evaluation awaits the independently curated reference set; expected answers must not be generated from these outputs. Useful reference fields include reference ID, official lab name, research title, leaders/aliases, source URLs, department inclusion and expected relationships. Keep the six excluded people as negative cases.
