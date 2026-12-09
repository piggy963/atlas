CREATE TABLE organizations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('university','institute','department','unit','centre')),
    ror_id TEXT UNIQUE,
    website TEXT
);
CREATE TABLE organization_relations (
    parent_id TEXT NOT NULL REFERENCES organizations(id),
    child_id TEXT NOT NULL REFERENCES organizations(id),
    relation TEXT NOT NULL DEFAULT 'part_of',
    PRIMARY KEY (parent_id, child_id, relation),
    CHECK (parent_id <> child_id)
);
CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id),
    kind TEXT NOT NULL CHECK (kind IN ('labs','pis')),
    url TEXT NOT NULL,
    config_json TEXT NOT NULL CHECK (json_valid(config_json)),
    enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
    last_success_at TEXT
);
CREATE TABLE collection_runs (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(id),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running','success','partial','failed','blocked')),
    mode TEXT NOT NULL CHECK (mode IN ('live','replay')),
    config_hash TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    pages INTEGER NOT NULL DEFAULT 0,
    rows_seen INTEGER NOT NULL DEFAULT 0,
    candidates_seen INTEGER NOT NULL DEFAULT 0,
    issues_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(issues_json))
);
CREATE TABLE fetches (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES collection_runs(id),
    requested_url TEXT NOT NULL,
    final_url TEXT,
    observed_at TEXT NOT NULL,
    status_code INTEGER,
    content_hash TEXT,
    cache_path TEXT,
    content_type TEXT,
    error TEXT,
    acquisition TEXT NOT NULL CHECK (acquisition IN ('live','replay'))
);
CREATE TABLE candidates (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(id),
    source_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('lab','researcher')),
    name TEXT NOT NULL,
    url TEXT,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    latest_fetch_id TEXT NOT NULL REFERENCES fetches(id),
    UNIQUE (source_id, source_key)
);
CREATE TABLE candidate_observations (
    candidate_id TEXT NOT NULL REFERENCES candidates(id),
    fetch_id TEXT NOT NULL REFERENCES fetches(id),
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    excerpt TEXT NOT NULL,
    PRIMARY KEY (candidate_id, fetch_id)
);
CREATE TABLE entities (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('lab','researcher','publication','programme','opportunity')),
    created_at TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'unreviewed'
        CHECK (review_status IN ('unreviewed','verified','disputed','excluded'))
);
CREATE TABLE labs (
    id TEXT PRIMARY KEY REFERENCES entities(id),
    name TEXT NOT NULL,
    website TEXT,
    active_status TEXT NOT NULL DEFAULT 'unknown'
        CHECK (active_status IN ('active','inactive','unknown','needs_verification')),
    summary TEXT
);
CREATE TABLE researchers (
    id TEXT PRIMARY KEY REFERENCES entities(id),
    name TEXT NOT NULL,
    official_profile TEXT,
    position TEXT,
    background TEXT
);
CREATE TABLE entity_aliases (
    entity_id TEXT NOT NULL REFERENCES entities(id),
    kind TEXT NOT NULL CHECK (kind IN ('name','url')),
    value TEXT NOT NULL,
    PRIMARY KEY (entity_id, kind, value)
);
CREATE TABLE external_identifiers (
    entity_id TEXT NOT NULL REFERENCES entities(id),
    scheme TEXT NOT NULL,
    value TEXT NOT NULL,
    verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified','verified','disputed')),
    PRIMARY KEY (scheme, value),
    UNIQUE (entity_id, scheme, value)
);
CREATE TABLE entity_redirects (
    old_id TEXT PRIMARY KEY REFERENCES entities(id),
    canonical_id TEXT NOT NULL REFERENCES entities(id),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (old_id <> canonical_id)
);
CREATE TABLE assertions (
    id TEXT PRIMARY KEY,
    entity_id TEXT REFERENCES entities(id),
    candidate_id TEXT REFERENCES candidates(id),
    field TEXT NOT NULL,
    value_json TEXT NOT NULL CHECK (json_valid(value_json)),
    fetch_id TEXT REFERENCES fetches(id),
    excerpt TEXT,
    evidence_type TEXT NOT NULL CHECK (evidence_type IN ('source','inferred','manual')),
    rule_version TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    valid_from TEXT,
    valid_until TEXT,
    review_status TEXT NOT NULL DEFAULT 'unreviewed'
        CHECK (review_status IN ('unreviewed','verified','disputed','rejected')),
    CHECK ((entity_id IS NOT NULL) <> (candidate_id IS NOT NULL)),
    CHECK (evidence_type <> 'source' OR (fetch_id IS NOT NULL AND excerpt IS NOT NULL)),
    CHECK (valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from)
);
CREATE TABLE source_entity_mappings (
    candidate_id TEXT PRIMARY KEY REFERENCES candidates(id),
    entity_id TEXT NOT NULL REFERENCES entities(id),
    assertion_id TEXT NOT NULL REFERENCES assertions(id)
);
CREATE TABLE affiliations (
    entity_id TEXT NOT NULL REFERENCES entities(id),
    organization_id TEXT NOT NULL REFERENCES organizations(id),
    role TEXT NOT NULL DEFAULT 'affiliated',
    valid_from TEXT,
    valid_until TEXT,
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    PRIMARY KEY (entity_id, organization_id, assertion_id),
    CHECK (valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from)
);
CREATE TABLE lab_leadership (
    lab_id TEXT NOT NULL REFERENCES labs(id),
    researcher_id TEXT NOT NULL REFERENCES researchers(id),
    role TEXT NOT NULL DEFAULT 'group_leader',
    valid_from TEXT,
    valid_until TEXT,
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    PRIMARY KEY (lab_id, researcher_id, assertion_id),
    CHECK (valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from)
);
CREATE TABLE publications (
    id TEXT PRIMARY KEY REFERENCES entities(id),
    title TEXT NOT NULL,
    doi TEXT UNIQUE,
    pmid TEXT UNIQUE,
    pmcid TEXT UNIQUE,
    openalex_id TEXT UNIQUE,
    published_on TEXT,
    work_type TEXT,
    abstract TEXT,
    license TEXT,
    full_text_url TEXT,
    pulled_status TEXT NOT NULL DEFAULT 'unknown'
);
CREATE TABLE publication_relations (
    publication_id TEXT NOT NULL REFERENCES publications(id),
    related_id TEXT NOT NULL REFERENCES publications(id),
    relation TEXT NOT NULL,
    PRIMARY KEY (publication_id, related_id, relation),
    CHECK (publication_id <> related_id)
);
CREATE TABLE authorships (
    publication_id TEXT NOT NULL REFERENCES publications(id),
    researcher_id TEXT NOT NULL REFERENCES researchers(id),
    author_position INTEGER,
    is_corresponding INTEGER CHECK (is_corresponding IN (0,1)),
    raw_affiliations_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(raw_affiliations_json)),
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    PRIMARY KEY (publication_id, researcher_id)
);
CREATE TABLE lab_publications (
    lab_id TEXT NOT NULL REFERENCES labs(id),
    publication_id TEXT NOT NULL REFERENCES publications(id),
    attribution TEXT NOT NULL CHECK (attribution IN ('confirmed','supported','uncertain','rejected')),
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    PRIMARY KEY (lab_id, publication_id)
);
CREATE TABLE terms (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    facet TEXT NOT NULL CHECK (facet IN ('topic','process','system','organism','experimental_method','computational_method')),
    ontology_uri TEXT,
    parent_id TEXT REFERENCES terms(id)
);
CREATE TABLE term_aliases (
    term_id TEXT NOT NULL REFERENCES terms(id),
    alias TEXT NOT NULL,
    ambiguous INTEGER NOT NULL DEFAULT 0 CHECK (ambiguous IN (0,1)),
    PRIMARY KEY (term_id, alias)
);
CREATE TABLE lab_terms (
    lab_id TEXT NOT NULL REFERENCES labs(id),
    term_id TEXT NOT NULL REFERENCES terms(id),
    attribution TEXT NOT NULL CHECK (attribution IN ('explicit_lab','attributed_publication','uncertain')),
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    PRIMARY KEY (lab_id, term_id, assertion_id)
);
CREATE TABLE contact_routes (
    id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL REFERENCES entities(id),
    kind TEXT NOT NULL CHECK (kind IN ('email','form','profile','programme')),
    value TEXT NOT NULL,
    assertion_id TEXT NOT NULL REFERENCES assertions(id)
);
CREATE TABLE programmes (
    id TEXT PRIMARY KEY REFERENCES entities(id),
    name TEXT NOT NULL,
    organization_id TEXT REFERENCES organizations(id),
    url TEXT
);
CREATE TABLE opportunities (
    id TEXT PRIMARY KEY REFERENCES entities(id),
    title TEXT NOT NULL,
    lab_id TEXT REFERENCES labs(id),
    programme_id TEXT REFERENCES programmes(id),
    url TEXT NOT NULL,
    student_level TEXT NOT NULL DEFAULT 'unknown',
    deadline TEXT,
    status TEXT NOT NULL DEFAULT 'unknown' CHECK (status IN ('open','closed','historical','unknown')),
    assertion_id TEXT NOT NULL REFERENCES assertions(id)
);
CREATE TABLE programme_participation (
    programme_id TEXT NOT NULL REFERENCES programmes(id),
    lab_id TEXT NOT NULL REFERENCES labs(id),
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    PRIMARY KEY (programme_id, lab_id, assertion_id)
);
CREATE TABLE recruitment_policies (
    id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL REFERENCES entities(id),
    student_level TEXT NOT NULL DEFAULT 'unknown',
    route TEXT NOT NULL CHECK (route IN ('direct_enquiry','programme','restricted','unknown')),
    eligibility_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(eligibility_json)),
    funding_status TEXT NOT NULL DEFAULT 'unknown',
    assertion_id TEXT NOT NULL REFERENCES assertions(id)
);
CREATE TABLE review_items (
    id TEXT PRIMARY KEY,
    candidate_id TEXT REFERENCES candidates(id),
    entity_id TEXT REFERENCES entities(id),
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved','dismissed')),
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT
);
CREATE UNIQUE INDEX review_candidate_reason ON review_items(candidate_id, reason)
    WHERE status = 'open';
CREATE INDEX candidate_kind ON candidates(kind);
CREATE INDEX run_source_status ON collection_runs(source_id, status);
CREATE INDEX assertion_entity_field ON assertions(entity_id, field);
CREATE INDEX assertion_candidate_field ON assertions(candidate_id, field);
CREATE INDEX fetch_run ON fetches(run_id);
