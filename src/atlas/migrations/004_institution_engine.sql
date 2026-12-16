CREATE TABLE configuration_snapshots (
    hash TEXT PRIMARY KEY,
    config_json TEXT NOT NULL CHECK(json_valid(config_json)),
    created_at TEXT NOT NULL
);
CREATE TABLE decision_configurations (
    decision_id TEXT PRIMARY KEY REFERENCES processing_decisions(id),
    config_hash TEXT NOT NULL REFERENCES configuration_snapshots(hash)
);
CREATE TABLE leadership_observations (
    lab_candidate_id TEXT NOT NULL REFERENCES candidates(id),
    fetch_id TEXT NOT NULL REFERENCES fetches(id),
    reference_json TEXT NOT NULL CHECK(json_valid(reference_json)),
    parser_version TEXT NOT NULL,
    PRIMARY KEY(lab_candidate_id,fetch_id,reference_json)
);
