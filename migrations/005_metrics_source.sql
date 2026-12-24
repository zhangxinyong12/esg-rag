-- 指标直答页码溯源：metrics 行记录抽取来源报告，fact 绑定 (source_report_id, page) 实现 100% 溯源。
ALTER TABLE annual.metrics ADD COLUMN IF NOT EXISTS source_report_id text;
