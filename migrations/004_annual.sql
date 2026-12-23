CREATE SCHEMA IF NOT EXISTS annual AUTHORIZATION postgres;
CREATE TABLE annual.reports (LIKE mineru.reports INCLUDING ALL);
CREATE TABLE annual.pages (LIKE mineru.pages INCLUDING ALL,
  FOREIGN KEY (report_id) REFERENCES annual.reports ON DELETE CASCADE);
CREATE TABLE annual.chunks (LIKE mineru.chunks INCLUDING ALL,
  FOREIGN KEY (report_id,page) REFERENCES annual.pages ON DELETE CASCADE);
CREATE TABLE annual.citations (LIKE mineru.citations INCLUDING ALL,
  FOREIGN KEY (report_id,page) REFERENCES annual.pages ON DELETE CASCADE);
CREATE TABLE annual.lexicon (LIKE mineru.lexicon INCLUDING ALL);
CREATE TABLE annual.artifacts (
    report_id text PRIMARY KEY REFERENCES annual.reports ON DELETE CASCADE,
    checksum text NOT NULL, version text NOT NULL, path text NOT NULL
);
GRANT USAGE ON SCHEMA annual TO esg_app, esg_loader;
GRANT SELECT ON ALL TABLES IN SCHEMA annual TO esg_app, esg_loader;
GRANT INSERT,UPDATE,DELETE ON annual.reports,annual.pages,annual.chunks,annual.lexicon,annual.artifacts TO esg_loader;
GRANT UPDATE (enabled) ON annual.reports TO esg_app;
GRANT INSERT, UPDATE ON annual.citations TO esg_app;


-- 财务指标结构化抽取表（混合架构：结构化直答路径）
CREATE TABLE IF NOT EXISTS annual.metrics (
    id serial PRIMARY KEY,
    company_code text NOT NULL,
    metric_year int NOT NULL,
    metric_name text NOT NULL,
    value text NOT NULL,
    value_num double precision,
    unit text,
    page int NOT NULL,
    source_section text,
    UNIQUE (company_code, metric_year, metric_name)
);
GRANT INSERT, SELECT, UPDATE ON annual.metrics TO esg_loader, esg_app;
GRANT USAGE, SELECT ON SEQUENCE annual.metrics_id_seq TO esg_loader, esg_app;
GRANT SELECT ON annual.metrics TO esg_app;
