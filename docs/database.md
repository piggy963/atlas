# Database structure

The database separates observations from canonical entities. A candidate is a source-local listing, while a lab or researcher is a reviewed persistent identity. Collection never assumes these are equivalent.

## Table groups

| Group | Tables | Purpose |
| --- | --- | --- |
| Institutional registry | organizations, organization_relations, sources | Scope, source configuration snapshots, organisational structure |
| Collection history | collection_runs, fetches | Configuration hash, parser version, outcome, observed pages and cached bodies |
| Discovery | candidates, candidate_observations | Stable source mappings and immutable per-fetch payloads |
| Canonical identity | entities, labs, researchers, entity_aliases, external_identifiers, entity_redirects, source_entity_mappings | Persistent UUIDs and reviewed identity mappings |
| Evidence and relationships | assertions, affiliations, lab_leadership, contact_routes | Field-level provenance and dated relationships |
| Publications | publications, publication_relations, authorships, lab_publications | Identifiers, versions, author affiliations, current-lab attribution |
| Classification | terms, term_aliases, lab_terms | Facets, synonyms, ontology mappings, and method attribution |
| Recruitment | programmes, opportunities, programme_participation, recruitment_policies | Student pathways and dated openings |
| Human review | review_items | Identity ambiguities and recorded resolutions |
| Description collection | description_observations, summary_passages, lab_enrichment_checks | Per-fetch passages, selected paragraph provenance and field completeness outcomes |
| Institution policies | leadership_observations, configuration_snapshots, decision_configurations | Explicit leader references and immutable configuration provenance for new processing decisions |
| Processing | processing_rules, processing_decisions, processing_state, entity_fields, profile_checks | Durable human rules, decision origin, department scope, selected field evidence and profile checks |

## Evidence rules

An assertion has either a candidate subject or a canonical entity subject. Source assertions require a fetch and an excerpt. Assertions record observation time separately from any known validity interval. `source`, `inferred`, and `manual` evidence remain distinct.

Relationships require assertion IDs. Manual acceptance verifies identity only. The separate processing stage resolves leadership from unique scoped name matches or manual aliases, backed by explicit directory leadership statements. Processing decisions record policy version and automatic/manual origin. See the [processing guide](processing.md).

Unknown activity, funding, eligibility, or availability must remain unknown. Missing values are not negative evidence. Method attribution distinguishes a stated lab method, a method in an attributed publication, and uncertain ownership.

## Collection invariants

- Candidate UUIDs persist through repeated collection of the same source key.
- Every fetch records its acquisition mode. Replay needs the original capture time and never establishes a successful live check.
- Older observations cannot overwrite newer candidate payloads. They can extend first-seen history.
- Raw fetch records survive parsing failures. Candidate writes and run completion commit together.
- Partial runs can add positive candidate evidence but never delete or retire existing records.
- There is no automatic deactivation or fuzzy name merging. Canonical merges require an explicit manual decision and preserve redirects.
- Counts are diagnostic signals, not proof of complete institutional coverage.
- One local process should write the database at a time. Parallel workers and orchestration are not implemented.

The source's latest configuration is stored in `sources.config_json`; each run stores its configuration hash and parser version. Commit configuration changes in version control to retain the corresponding historical configuration. SQL migrations apply once, transactionally, with their version recorded in `schema_migrations`. The second migration adds processing rules and decisions, selected field pointers, profile checks, scoped inclusion state, and separate lab research titles.

## Data handling

The database, cache and exports are local and gitignored. Back up the SQLite database together with its cache if you need replayable provenance. Raw bodies and internal review reasons do not belong in public exports. Upstream content and ontology reuse conditions need assessment before redistributing richer data; the software's eventual licence does not license upstream material.

Publication enrichment, classification, recruitment extraction, and institution-sharded releases have storage structures but no collection implementation yet.

Migration 003 adds description observations, summary passage provenance and lab enrichment checks. Summary observations are immutable; selected passage order is rebuilt during reconciliation. Composite summary assertions reference their constituent assertions rather than claiming a single source page.

Migration 004 adds institution-independent leadership references and configuration provenance. Paired records remain separate candidates, distinguished by source key and entity kind. Existing version-one keys, UUIDs, human rules and historical policy labels are preserved. New memberships use the neutral `member` role; historical departmental roles remain as originally recorded.
