CREATE TABLE reports (
    id text PRIMARY KEY CHECK (id ~ '^[0-9]{1,24}$'),
    code text NOT NULL CHECK (code ~ '^[0-9]{6}$'),
    name text NOT NULL, year int NOT NULL, disclosed int NOT NULL,
    title text NOT NULL, url text NOT NULL, path text NOT NULL UNIQUE,
    sha256 text NOT NULL UNIQUE, pages int NOT NULL CHECK (pages > 0),
    enabled boolean NOT NULL DEFAULT true,
    UNIQUE (code, year)
);

CREATE TABLE pages (
    report_id text REFERENCES reports ON DELETE CASCADE,
    page int CHECK (page > 0), outline text NOT NULL, body text NOT NULL,
    PRIMARY KEY (report_id, page)
);

CREATE TABLE chunks (
    id bigint PRIMARY KEY,
    report_id text NOT NULL, page int NOT NULL, section text NOT NULL, body text NOT NULL,
    fingerprint text NOT NULL, terms jsonb NOT NULL, term_count int NOT NULL,
    FOREIGN KEY (report_id, page) REFERENCES pages ON DELETE CASCADE
);
CREATE INDEX chunks_report ON chunks (report_id, page);
CREATE INDEX chunks_terms ON chunks USING gin (terms);
CREATE INDEX chunks_fingerprint ON chunks (fingerprint);
CREATE TABLE lexicon (term text PRIMARY KEY, idf float8 NOT NULL);

-- 模型是主键的一部分。同文不同页可共享文档向量，查询向量独立授权。
CREATE TABLE embeddings (
    model text, fingerprint text, embedding vector(1024) NOT NULL,
    PRIMARY KEY (model, fingerprint)
);
CREATE TABLE query_embeddings (LIKE embeddings INCLUDING ALL);
CREATE TABLE model_cache (fingerprint text PRIMARY KEY, payload jsonb NOT NULL);
CREATE TABLE usage_log (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), created_at timestamptz NOT NULL DEFAULT now(),
    model text NOT NULL, purpose text NOT NULL, total int NOT NULL, output int NOT NULL
);
CREATE TABLE citations (
    report_id text, page int, cited_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (report_id, page), FOREIGN KEY (report_id, page) REFERENCES pages ON DELETE CASCADE
);
CREATE TABLE admin_tokens (
    digest text PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('code', 'session')),
    expires_at timestamptz NOT NULL
);

GRANT USAGE ON SCHEMA rag TO esg_app, esg_loader;
GRANT SELECT ON reports, pages, chunks, embeddings, lexicon, citations TO esg_app, esg_loader;
GRANT SELECT, INSERT ON usage_log, query_embeddings, model_cache TO esg_app, esg_loader;
GRANT INSERT, UPDATE, DELETE ON reports, pages, chunks, lexicon TO esg_loader;
GRANT INSERT ON embeddings TO esg_loader;
GRANT UPDATE (enabled) ON reports TO esg_app;
GRANT INSERT, UPDATE ON citations TO esg_app;
GRANT SELECT, INSERT, DELETE ON admin_tokens TO esg_app;
