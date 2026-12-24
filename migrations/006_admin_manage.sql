-- 管理后台文档管理权限：上传与删除由 esg_app（api）执行，需 INSERT/DELETE。
GRANT INSERT ON annual.reports TO esg_app;
GRANT DELETE ON annual.reports, annual.pages, annual.chunks,
             annual.artifacts, annual.citations, annual.metrics TO esg_app;
