"""双路径原型对比：结构化指标直答 vs RAG 管线生成（同一问题）。"""
import json
import subprocess
import time

SQL = ("SELECT metric_name, metric_year, value, unit, page FROM annual.metrics "
       "WHERE company_code='600233' AND metric_year BETWEEN 2024 AND 2025 "
       "AND metric_name IN ('员工总数','研发费用','营业收入','归属于上市公司股东的净利润') "
       "ORDER BY metric_year, metric_name;")


def direct_path():
    t0 = time.time()
    r = subprocess.run(
        ["docker", "compose", "-p", "esg-rag", "exec", "-T", "db", "sh", "-c",
         "PGPASSWORD=$(cat /run/db/password) psql -h 127.0.0.1 -U postgres -d esg -tA"],
        capture_output=True, input=(SQL + "\n").encode("utf-8"), timeout=60)
    out = r.stdout.decode("utf-8", "replace")
    rows = [l.split("|") for l in out.strip().splitlines() if l.strip()]
    ms = (time.time() - t0) * 1000
    return rows, ms


def main():
    rows, ms = direct_path()
    print("== 直接回答路径（metrics 表查询，无 LLM）==")
    print(f"延迟 {ms:.0f} ms（含容器 exec 开销）、LLM 调用 0 次、费用 0 元")
    for l in rows:
        if len(l) >= 5:
            print(f"  {l[0]} {l[1]}: {l[2]} {l[3]} （年报第 {l[4]} 页）")

    print()
    print("== RAG 路径（既有管线，来自 accept1b 实测）==")
    d = json.load(open("D:/esg-rag-clean/accept1b.json", encoding="utf-8"))
    st = d["pipeline"]["stages"]
    print("facts:", len(d.get("facts", [])), "条；总耗时 6.36 s；LLM 调用 4 次（分解/嵌入/重排/生成），"
          "Langfuse 计费合计 ≈0.0125 元")
    for f in d.get("facts", []):
        print(f"  {f.get('claim', '')[:55]} （{f.get('name')} {f.get('year')} 年第 {f.get('page')} 页）")
    print("  RAG 未覆盖：员工数量、净利润（召回排序竞争）；研发支出已由直答路径补齐")


main()
