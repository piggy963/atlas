CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE researcher_refs (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, source_database TEXT NOT NULL,
 openalex_id TEXT, orcid TEXT, identity_status TEXT NOT NULL DEFAULT 'unresolved',
 benchmark_status TEXT NOT NULL DEFAULT 'not_checked', evidence_json TEXT NOT NULL DEFAULT '{}',
 updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX verified_author ON researcher_refs(openalex_id)
 WHERE identity_status IN ('verified','manual') AND openalex_id IS NOT NULL;
CREATE TABLE identity_observations (
 id TEXT PRIMARY KEY, researcher_id TEXT NOT NULL REFERENCES researcher_refs(id),
 author_id TEXT, status TEXT NOT NULL, evidence_json TEXT NOT NULL,
 fingerprint TEXT NOT NULL UNIQUE, observed_at TEXT NOT NULL
);
CREATE TABLE reviews (
 id INTEGER PRIMARY KEY, researcher_id TEXT REFERENCES researcher_refs(id),
 publication_id TEXT, reason TEXT NOT NULL, evidence_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'open', resolution TEXT, created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX open_review ON reviews(COALESCE(researcher_id,''),COALESCE(publication_id,''),reason)
 WHERE status='open';
CREATE TABLE runs (
 id TEXT PRIMARY KEY, operation TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
 status TEXT NOT NULL DEFAULT 'running', config_json TEXT NOT NULL, summary_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE publications (
 id TEXT PRIMARY KEY, openalex_id TEXT NOT NULL UNIQUE, doi TEXT UNIQUE, pmid TEXT, pmcid TEXT,
 title TEXT NOT NULL, published_on TEXT NOT NULL, work_type TEXT NOT NULL,
 journal TEXT, access_json TEXT NOT NULL, abstract TEXT NOT NULL,
 abstract_source TEXT NOT NULL, abstract_method TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE authorships (
 publication_id TEXT NOT NULL REFERENCES publications(id),
 researcher_id TEXT NOT NULL REFERENCES researcher_refs(id), openalex_author_id TEXT NOT NULL,
 byline_index INTEGER, author_position TEXT, is_corresponding INTEGER,
 affiliations_json TEXT NOT NULL DEFAULT '[]', evidence_hash TEXT NOT NULL,
 PRIMARY KEY(publication_id,researcher_id)
);
CREATE TABLE terms (
 namespace TEXT NOT NULL, id TEXT NOT NULL, label TEXT NOT NULL,
 PRIMARY KEY(namespace,id)
);
CREATE TABLE publication_terms (
 publication_id TEXT NOT NULL REFERENCES publications(id), namespace TEXT NOT NULL,
 term_id TEXT NOT NULL, source TEXT NOT NULL, score REAL, qualifiers_json TEXT NOT NULL DEFAULT '[]',
 attributes_json TEXT NOT NULL DEFAULT '{}',
 PRIMARY KEY(publication_id,namespace,term_id,source),
 FOREIGN KEY(namespace,term_id) REFERENCES terms(namespace,id)
);
CREATE TABLE locations (
 publication_id TEXT NOT NULL REFERENCES publications(id), url TEXT NOT NULL,
 kind TEXT NOT NULL, is_oa INTEGER, license TEXT, source TEXT NOT NULL,
 PRIMARY KEY(publication_id,url,kind,source)
);
CREATE TABLE abstract_observations (
 id TEXT PRIMARY KEY, work_id TEXT NOT NULL, text TEXT NOT NULL, source_url TEXT NOT NULL,
 method TEXT NOT NULL, content_hash TEXT NOT NULL, observed_at TEXT NOT NULL,
 extra_json TEXT NOT NULL DEFAULT '{}', UNIQUE(work_id,content_hash,method)
);
CREATE TABLE attempts (
 id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
 researcher_id TEXT REFERENCES researcher_refs(id), work_id TEXT, outcome TEXT NOT NULL,
 detail TEXT NOT NULL, observed_at TEXT NOT NULL
);
CREATE TABLE selections (
 researcher_id TEXT NOT NULL REFERENCES researcher_refs(id),
 publication_id TEXT NOT NULL REFERENCES publications(id), rank INTEGER NOT NULL CHECK(rank BETWEEN 1 AND 5),
 run_id TEXT NOT NULL REFERENCES runs(id), PRIMARY KEY(researcher_id,publication_id),
 UNIQUE(researcher_id,rank)
);
CREATE VIEW current_publications AS
 SELECT s.researcher_id,s.rank,p.* FROM selections s JOIN publications p ON p.id=s.publication_id;
