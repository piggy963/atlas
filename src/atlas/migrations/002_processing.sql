ALTER TABLE labs ADD COLUMN research_title TEXT;
CREATE TABLE processing_rules (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id),
    kind TEXT NOT NULL CHECK (kind IN ('lab','researcher')),
    action TEXT NOT NULL CHECK (action IN ('alias','exclude')),
    match_type TEXT NOT NULL CHECK (match_type IN ('name','url')),
    match_value TEXT NOT NULL,
    normalized_value TEXT NOT NULL,
    target_entity_id TEXT REFERENCES entities(id),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    CHECK ((action='alias' AND target_entity_id IS NOT NULL) OR action='exclude')
);
CREATE UNIQUE INDEX active_processing_rule ON processing_rules
    (organization_id,kind,match_type,normalized_value) WHERE active=1;
CREATE TABLE processing_decisions (
    id TEXT PRIMARY KEY,
    candidate_id TEXT REFERENCES candidates(id),
    entity_id TEXT REFERENCES entities(id),
    organization_id TEXT NOT NULL REFERENCES organizations(id),
    action TEXT NOT NULL,
    method TEXT NOT NULL CHECK (method IN ('automatic','manual')),
    policy_version TEXT NOT NULL,
    rule_id TEXT REFERENCES processing_rules(id),
    detail_json TEXT NOT NULL CHECK (json_valid(detail_json)),
    fingerprint TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE entity_fields (
    entity_id TEXT NOT NULL REFERENCES entities(id),
    field TEXT NOT NULL,
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    priority INTEGER NOT NULL,
    PRIMARY KEY (entity_id,field)
);
CREATE TABLE processing_state (
    candidate_id TEXT NOT NULL REFERENCES candidates(id),
    organization_id TEXT NOT NULL REFERENCES organizations(id),
    scope_status TEXT NOT NULL CHECK (scope_status IN ('included','excluded','unresolved')),
    policy_version TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (candidate_id,organization_id)
);
CREATE TABLE profile_checks (
    candidate_id TEXT PRIMARY KEY REFERENCES candidates(id),
    fetch_id TEXT NOT NULL REFERENCES fetches(id),
    checked_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('success','failed','skipped'))
);
CREATE INDEX decisions_entity ON processing_decisions(entity_id);
CREATE INDEX state_scope ON processing_state(organization_id,scope_status);
