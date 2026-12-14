CREATE TABLE description_observations (
    candidate_id TEXT NOT NULL REFERENCES candidates(id),
    fetch_id TEXT NOT NULL REFERENCES fetches(id),
    source_url TEXT NOT NULL,
    method TEXT NOT NULL CHECK(method IN ('explicit','fallback','none','legacy')),
    paragraphs_json TEXT NOT NULL CHECK(json_valid(paragraphs_json)),
    observed_at TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    PRIMARY KEY(candidate_id,fetch_id,parser_version)
);
CREATE TABLE summary_passages (
    lab_id TEXT NOT NULL REFERENCES labs(id),
    position INTEGER NOT NULL,
    text TEXT NOT NULL,
    assertion_id TEXT NOT NULL REFERENCES assertions(id),
    method TEXT NOT NULL,
    PRIMARY KEY(lab_id,position)
);
CREATE TABLE lab_enrichment_checks (
    candidate_id TEXT PRIMARY KEY REFERENCES candidates(id),
    run_id TEXT NOT NULL REFERENCES collection_runs(id),
    checked_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reasons_json TEXT NOT NULL CHECK(json_valid(reasons_json)),
    pages INTEGER NOT NULL
);
