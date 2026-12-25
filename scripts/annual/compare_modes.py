"""VLM（API hybrid 引擎）与本地 CPU pipeline 的解析对比：财务数字精确比对 + 结构统计。
用法：python scripts/annual/compare_modes.py"""
import glob
import json
import re
import zipfile
from pathlib import Path

CMP = Path("D:/esg-rag-clean/.rag/compare")

# 已知真值（annual.metrics 已入库的圆通行 + 申通 2024 年报 VLM 版定位的披露值）
KNOWN_BY_SAMPLE = {
    "yt": {
        "营业收入(元)": "69,032,666,856.95",
        "净利润(归母,万元)": "401,233.39",
        "员工总数(人,2024)": "19,497",
        "研发费用(元)": "168,931,472.92",
        "总资产(万元)": "4,829,406.39",
    },
    "st": {
        "营业收入(元)": "48,543,032,234.43",
        "归母净利润(元)": "1,913,919,697.38",
        "营业收入(亿元表述)": "485.43",
        "归母净利润(亿元表述)": "19.14",
    },
}


def read_md(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def find_value(md: str, raw: str) -> bool:
    """已知值在 md 中出现（容忍千分位/全角/去空格差异）。"""
    variants = {raw, raw.replace(",", ""), raw.replace(",", "").replace(".", "")}
    flat = md.replace(" ", "").replace(",", "")
    return any(v.replace(",", "").replace(" ", "") in md.replace(" ", "") for v in variants) \
        or raw.replace(",", "") in flat


def struct_stats(md: str) -> dict:
    headings = re.findall(r"^(#{1,6})\s", md, flags=re.M)
    return dict(
        chars=len(md),
        tables=md.count("<table") + len(re.findall(r"^\s*\|.*\|\s*$", md, flags=re.M)) // 6,
        h1=len([h for h in headings if len(h[0]) == 1]),
        headings_total=len(headings),
        images=md.count("![]") + md.count("!\\["),
        formulas=len(re.findall(r"\$\$?.*?\$\$?", md)),
        numeric_hits=len(re.findall(r"\d{1,3}(?:,\d{3})+\.\d{2}", md)),
    )


def compare_one(name: str, vlm_md: str, pipe_md: str, known: dict):
    print(f"\n===== {name} =====")
    print(f"{'指标':<22}{'VLM':>12}{'pipeline':>12}")
    sv, sp = struct_stats(vlm_md), struct_stats(pipe_md)
    for k in ("chars", "tables", "headings_total", "h1", "images", "formulas", "numeric_hits"):
        print(f"{k:<22}{sv[k]:>12}{sp[k]:>12}")
    print("\n已知值命中（精确比对）：")
    for label, raw in known.items():
        hit_v = "✓" if find_value(vlm_md, raw) else "✗"
        hit_p = "✓" if find_value(pipe_md, raw) else "✗"
        print(f"  {label:<24} VLM {hit_v}   pipeline {hit_p}")


SAMPLES = [("yt-p1", "圆通2024 p1"), ("yt-p2", "圆通2024 p2"),
           ("st-p1", "申通2024 p1"), ("st-p2", "申通2024 p2")]


def main():
    for key, label in SAMPLES:
        vlm_files = glob.glob(str(CMP / "vlm" / key / "**/full.md"), recursive=True)
        pipe_files = glob.glob(str(CMP / "pipeline" / "api" / key / "**/full.md"), recursive=True)
        if not vlm_files:
            print(f"\n{key}: VLM 版缺失")
            continue
        vlm = read_md(Path(vlm_files[0]))
        pipe = read_md(Path(pipe_files[0])) if pipe_files else ""
        if pipe:
            compare_one(label, vlm, pipe, KNOWN_BY_SAMPLE.get(key.split("-")[0], {}))
        else:
            print(f"\n{key}: pipeline 结果待产出")


if __name__ == "__main__":
    main()
