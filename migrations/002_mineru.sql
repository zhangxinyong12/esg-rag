-- 检索时仅一个版本在 search_path 内。模型缓存按模型与输入摘要在 rag 中共享。
CREATE TABLE mineru.reports (LIKE rag.reports INCLUDING ALL);
CREATE TABLE mineru.pages (LIKE rag.pages INCLUDING ALL,
  FOREIGN KEY (report_id) REFERENCES mineru.reports ON DELETE CASCADE);
CREATE TABLE mineru.chunks (LIKE rag.chunks INCLUDING ALL,
  FOREIGN KEY (report_id,page) REFERENCES mineru.pages ON DELETE CASCADE);
CREATE TABLE mineru.citations (LIKE rag.citations INCLUDING ALL,
  FOREIGN KEY (report_id,page) REFERENCES mineru.pages ON DELETE CASCADE);
CREATE TABLE mineru.lexicon (LIKE rag.lexicon INCLUDING ALL);
CREATE TABLE mineru.artifacts (
    report_id text PRIMARY KEY REFERENCES mineru.reports ON DELETE CASCADE,
    checksum text NOT NULL, version text NOT NULL, path text NOT NULL
);
GRANT USAGE ON SCHEMA mineru TO esg_app, esg_loader;
GRANT SELECT ON ALL TABLES IN SCHEMA mineru TO esg_app, esg_loader;
GRANT INSERT,UPDATE,DELETE ON mineru.reports,mineru.pages,mineru.chunks,mineru.lexicon,mineru.artifacts TO esg_loader;
GRANT UPDATE (enabled) ON mineru.reports TO esg_app;
GRANT INSERT, UPDATE ON mineru.citations TO esg_app;
