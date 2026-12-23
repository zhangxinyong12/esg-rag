"""年报试点 P2.5：从年报切块抽取结构化指标入 metrics 表（规则定位章节 + LLM 解析表格）。"""
import json, re, sys

sys.path.insert(0, "/app")
from src.rag.database import connect
from src.rag import bailian

REPORT_IDS = ("1223374217", "1225153858")
CODE = "600233"
NAME = "圆通速递"

DDL = """CREATE TABLE IF NOT EXISTS annual.metrics (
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
)"""


def chunks_for(db, where, params):
    return db.execute(f"""SELECT page, section, body FROM chunks WHERE report_id = ANY(%s) AND {where}
                          ORDER BY report_id, page""", (list(REPORT_IDS), *params)).fetchall()


def llm_json(system, user):
    data = bailian.generate([{"role": "system", "content": system},
                             {"role": "user", "content": user}])
    raw = json.dumps(data, ensure_ascii=False)
    m = re.search(r"\{.*\}", raw, re.S)
    return json.loads(m.group(0))


def num(v):
    try:
        return float(re.sub(r"[^0-9.\-]", "", str(v)))
    except Exception:
        return None


with connect() as db:
    rows = []

    # —— 1) 第二节 主要会计数据和财务指标（近三年标准表）——
    main = chunks_for(db, "(section LIKE '%%主要会计数据%%' OR section LIKE '%%主要财务指标%%')", ())
    print("主要会计数据 chunks:", len(main), [m[0] for m in main], flush=True)
    text = "\n\n".join(f"[{r[0]}页|{r[1]}]\n{r[2]}" for r in main)
    out = llm_json(
        "你是财报数据抽取器。输入是年报「主要会计数据和财务指标」章节的文本（含近三年对比表）。",
        "请抽取下表全部指标行，输出 JSON：{\"metrics\":[{\"metric\":\"指标名\",\"unit\":\"单位或空\","
        "\"values\":{\"年份\":数值字符串}}]}。要求：逐行抽取，不遗漏；年份为该列对应的报告年度；"
        "数值保留原文（含千分位与小数）；只输出 JSON。文本：\n" + text[:16000])
    metrics = out.get("metrics", [])
    print("第二节抽取行数:", len(metrics), "| 原始:", json.dumps(out, ensure_ascii=False)[:300], flush=True)
    for m in metrics:
        for year, value in (m.get("values") or {}).items():
            ym = re.search(r"(20\d\d)", str(year))
            if not ym:
                continue
            year = ym.group(1)
            rows.append(dict(company_code=CODE, metric_year=int(year), metric_name=m["metric"],
                             value=str(value), value_num=num(value), unit=m.get("unit") or "",
                             page=main[0][0], source_section=main[0][1]))

    # —— 2) 员工概况表 ——
    emp = chunks_for(db, "(section LIKE '%%员工情况%%' OR body LIKE '%%在职员工的数量%%' OR body LIKE '%%员工总数%%')", ())
    print("员工概况 chunks:", len(emp), [e[0] for e in emp], flush=True)
    if emp:
        text = "\n\n".join(f"[{r[0]}页|{r[1]}]\n{r[2]}" for r in emp)
        out = llm_json(
            "你是财报数据抽取器。输入是年报员工概况章节文本（含员工总数近三年表格）。",
            "请抽取员工总数行，输出 JSON：{\"metrics\":[{\"metric\":\"员工总数\",\"unit\":\"人\","
            "\"values\":{\"年份\":数值字符串}}]}。年份为列对应的报告年度。只输出 JSON。文本：\n" + text[:4000])
        for m in out.get("metrics", []):
            for year, value in (m.get("values") or {}).items():
                ym = re.search(r"(20\d\d)", str(year))
                if not ym:
                    continue
                year = ym.group(1)
                rows.append(dict(company_code=CODE, metric_year=int(year), metric_name=m["metric"],
                                 value=str(value), value_num=num(value), unit=m.get("unit") or "人",
                                 page=emp[0][0], source_section=emp[0][1]))

    # —— 3) 合并利润表核心行项（研发费用/营业总收入/营业成本等）——
    inc = chunks_for(db, "section LIKE '%%合并利润表%%'", ())
    print("合并利润表 chunks:", len(inc), [i[0] for i in inc], flush=True)
    if inc:
        text = "\n\n".join(f"[{r[0]}页|{r[1]}]\n{r[2]}" for r in inc)
        out = llm_json(
            "你是财报数据抽取器。输入是年报合并利润表部分文本。",
            "请抽取以下行项最近两个年度的数值：营业总收入、营业收入、营业成本、研发费用、销售费用、"
            "管理费用、财务费用、营业利润、利润总额、净利润。输出 JSON：{\"metrics\":[{\"metric\":\"行项名\","
            "\"values\":{\"年份\":数值字符串}}]}。年份为利润表列对应的年度（本期与上期）。数值保留原文。"
            "找不到的行项不要编造。文本：\n" + text[:12000])
        for m in out.get("metrics", []):
            for year, value in (m.get("values") or {}).items():
                ym = re.search(r"(20\d\d)", str(year))
                if not ym:
                    continue
                year = ym.group(1)
                rows.append(dict(company_code=CODE, metric_year=int(year), metric_name=m["metric"],
                                 value=str(value), value_num=num(value), unit="元",
                                 page=inc[0][0], source_section=inc[0][1]))

    # —— 入库（按 公司+年度+指标名 幂等）——
    ok = 0
    for r in rows:
        db.execute("""INSERT INTO metrics(company_code,metric_year,metric_name,value,value_num,unit,page,source_section)
            VALUES (%(company_code)s,%(metric_year)s,%(metric_name)s,%(value)s,%(value_num)s,%(unit)s,%(page)s,%(source_section)s)
            ON CONFLICT (company_code,metric_year,metric_name) DO UPDATE
            SET value=EXCLUDED.value, value_num=EXCLUDED.value_num, unit=EXCLUDED.unit,
                page=EXCLUDED.page, source_section=EXCLUDED.source_section""", r)
        ok += 1
    total = db.execute("SELECT count(*) FROM metrics").fetchone()[0]
    print(f"抽取入库 {ok} 行，metrics 表合计 {total} 行", flush=True)

    # —— 覆盖清单 ——
    for r in db.execute("""SELECT metric_name, metric_year, value, page FROM metrics
                           ORDER BY metric_name, metric_year""").fetchall():
        print(" ", r[0], r[1], r[2], f"p{r[3]}", flush=True)
