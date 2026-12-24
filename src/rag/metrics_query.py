"""结构化指标直答路径：指标类问题查 metrics 表，纯查表零 LLM 调用返回精确值与页码。
别名→标准指标名映射覆盖 L1+L2 全字段；命中分级 all/partial/none 供管线分流。"""
import re

# 问题关键词 → metrics 表标准指标名。长键优先匹配（sorted by len desc），
# 避免「净利润」抢先命中「归属于上市公司股东的净利润」类长名。
METRIC_ALIASES = {
    "员工总数": "员工总数", "员工数量": "员工总数", "在职员工": "员工总数",
    "研发费用": "研发费用", "研发投入": "研发费用", "研发支出": "研发费用",
    "营业总收入": "营业总收入",
    "营业收入": "营业收入", "营收": "营业收入", "年收入": "营业收入",
    "归属于上市公司股东的净利润": "归属于上市公司股东的净利润",
    "净利润": "归属于上市公司股东的净利润", "净收入": "归属于上市公司股东的净利润",
    "扣除非经常性损益的净利润": "归属于上市公司股东的扣除非经常性损益的净利润",
    "扣非净利润": "归属于上市公司股东的扣除非经常性损益的净利润",
    "基本每股收益": "基本每股收益(元/股)", "稀释每股收益": "稀释每股收益(元/股)",
    "加权平均净资产收益率": "加权平均净资产收益率(%)",
    "扣非加权平均净资产收益率": "扣除非经常性损益后的加权平均净资产收益率(%)",
    "总资产": "总资产", "归属于上市公司股东的净资产": "归属于上市公司股东的净资产",
    "归母净资产": "归属于上市公司股东的净资产",
    "经营活动产生的现金流量净额": "经营活动产生的现金流量净额", "经营现金流": "经营活动产生的现金流量净额",
    "利润总额": "利润总额", "营业利润": "营业利润", "营业成本": "营业成本",
    "销售费用": "销售费用", "管理费用": "管理费用", "财务费用": "财务费用",
}
_ALIASES_BY_LEN = sorted(METRIC_ALIASES, key=len, reverse=True)
_YEAR_RE = re.compile(r"20\d\d")


def extract_metrics(q):
    """问题文本 → 有序去重的标准指标名列表（别名按长度降序扫描）。"""
    found = []
    for alias in _ALIASES_BY_LEN:
        if alias in q:
            name = METRIC_ALIASES[alias]
            if name not in found:
                found.append(name)
    return found


def extract_years(q):
    """问题文本中的年份（去重升序）；无年份返回空列表。"""
    return sorted({int(y) for y in _YEAR_RE.findall(q)})


def query_metrics(q, companies, years, db):
    """指标类问题查 metrics 表。返回 {"status": "all"|"partial"|"none",
    "facts": api facts 形状列表, "matched"/"missing": 标准指标名列表}。
    db 由调用方注入（生产=Search 连接，测试=替身）；companies/years 为 scope 解析结果。"""
    wanted_names = extract_metrics(q)
    wanted_years = extract_years(q) or sorted(years or [])
    if not wanted_names or not companies or not wanted_years:
        return {"status": "none", "facts": [], "matched": [], "missing": []}

    rows = db.execute("""SELECT company_code, metric_name, metric_year, value, unit, page,
        source_section, source_report_id
        FROM metrics WHERE company_code = ANY(%s) AND metric_year = ANY(%s) AND metric_name = ANY(%s)
        ORDER BY metric_year, metric_name""",
        (list(companies), wanted_years, wanted_names)).fetchall()
    # 请求按 (指标, 年度) 配对判定：问 2023 年销售费用不得用 2024 行冒充，
    # missing 构造为自然语句供混合路径的定向子查询使用。
    wanted = [(n, y) for n in wanted_names for y in wanted_years]
    have = {(r[1], r[2]) for r in rows}
    matched = [n for n in wanted_names if any((n, y) in have for y in wanted_years)]
    missing = [f"{y}年{n}" for n, y in wanted if (n, y) not in have]
    if not matched:
        return {"status": "none", "facts": [], "matched": [], "missing": missing}

    # fact 绑定抽取来源报告（source_report_id），页码溯源 100% 准确；
    # 兼容尚未回填的旧行：缺来源时回退 (code, metric_year) 的年报行。
    source_ids = {r[7] for r in rows if r[7]}
    report_rows = {r[0]: r for r in db.execute(
        """SELECT id, code, name, title, pages FROM reports WHERE id = ANY(%s)""",
        (list(source_ids),)).fetchall()}
    if not source_ids:
        report_rows = {(r[0], r[1]): r for r in db.execute(
            """SELECT code, year, id, name, title, pages FROM reports
               WHERE code = ANY(%s) AND year = ANY(%s)""",
            (list(companies), wanted_years)).fetchall()}
    status = "all" if not missing else "partial"

    facts = []
    for code, name, year, value, unit, page, section, source_id in rows:
        if source_id and source_id in report_rows:
            rid, _, company_name, title, total_pages = report_rows[source_id]
        else:
            _, _, rid, company_name, title, total_pages = report_rows.get((code, year),
                                                                          (None, None, None, code, "", 0))
        quote = _table_line(db, source_id or rid, page, name)
        facts.append(dict(id=rid, code=code, name=company_name, year=year,
                          title=title, pages=total_pages,
                          page=page if quote else None, section=section,
                          claim=f"{company_name}{year}年{name}为{value}{(' ' + unit) if unit else ''}",
                          quote=quote or name))
    facts.sort(key=lambda f: (f["year"], f["claim"]))
    return {"status": status, "facts": facts, "matched": matched, "missing": missing}


def _table_line(db, report_id, page, metric_name):
    """来源报告对应页的切块原文中取含指标名的表格行（逐字引用）。
    该页落空则降级在来源报告全文搜索；仍落空返回 None（调用方去掉页码链接）。"""
    if not report_id:
        return None
    for sql, params in (
            ("""SELECT body FROM chunks WHERE report_id = %s AND page = %s""",
             (report_id, page)),
            ("""SELECT body FROM chunks WHERE report_id = %s AND body LIKE %s
                ORDER BY page LIMIT 12""", (report_id, f"%{metric_name}%"))):
        for (body,) in db.execute(sql, params).fetchall():
            for line in body.splitlines():
                if metric_name in line or metric_name.split("(")[0] in line:
                    return line.strip()
    return None
