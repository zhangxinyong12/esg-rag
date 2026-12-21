-- 父子检索独立存储分块和词项。元数据和物理页与同版本结构化语料共用。
CREATE TABLE family.artifacts (
  report_id text PRIMARY KEY REFERENCES mineru.reports ON DELETE CASCADE,
  checksum text NOT NULL, source_version text NOT NULL, version text NOT NULL
);
CREATE VIEW family.reports AS
  SELECT r.* FROM mineru.reports r JOIN family.artifacts f ON f.report_id=r.id
  JOIN mineru.artifacts a ON a.report_id=r.id AND a.checksum=f.checksum AND a.version=f.source_version;
CREATE VIEW family.pages AS
  SELECT p.* FROM mineru.pages p JOIN family.reports r ON r.id=p.report_id;
CREATE TABLE family.parents (
  id bigint PRIMARY KEY, report_id text NOT NULL REFERENCES family.artifacts ON DELETE CASCADE,
  section text NOT NULL, passages jsonb NOT NULL, UNIQUE(report_id,id)
);
CREATE TABLE family.chunks (
  LIKE mineru.chunks INCLUDING ALL,
  parent_id bigint NOT NULL,
  FOREIGN KEY (report_id,page) REFERENCES mineru.pages ON DELETE CASCADE,
  FOREIGN KEY (report_id,parent_id) REFERENCES family.parents(report_id,id) ON DELETE CASCADE
);
CREATE TABLE family.lexicon (LIKE mineru.lexicon INCLUDING ALL);
CREATE TABLE family.citations (LIKE mineru.citations INCLUDING ALL,
  FOREIGN KEY (report_id,page) REFERENCES mineru.pages ON DELETE CASCADE);
GRANT USAGE ON SCHEMA family TO esg_app, esg_loader;
GRANT SELECT ON ALL TABLES IN SCHEMA family TO esg_app, esg_loader;
GRANT INSERT,UPDATE,DELETE ON family.artifacts,family.chunks,family.parents,family.lexicon TO esg_loader;
GRANT INSERT,UPDATE ON family.citations TO esg_app;
