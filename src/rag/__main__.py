"""python -m src.rag --help"""
import argparse
import sys
from contextlib import closing

from . import bailian, evaluate, index
from .database import connect
from .search import EMPTY, Search, answer, scope


def usage():
    with connect() as db:
        rows = bailian.usage(db)
    amount = sum(r["cost"] for r in rows)
    for r in rows:
        print("{model} {task} {count} 次，输入 {input}，输出 {output}，约 {cost:.6f} 元".format(**r))
    print(f"成功响应按北京地域公开原价估算共 {amount:.6f} 元，未扣除免费额度或优惠。")


def ask(search, args):
    q = args.question.strip()
    if not q or len(q) > 500:
        raise ValueError("请提供 1 至 500 字的问题")
    filt = scope(q, args.company, args.year)
    if not args.offline:
        try:
            v = search.prepare(args.model, [q])[0]
            hits = search.rank(q, filt, v, rerank=args.rerank, k=8)
            print(answer(q, hits, search, filt) if hits else EMPTY)
            return
        except bailian.ServiceError as e:
            print(f"{e}，已改用离线检索。", file=sys.stderr)
    hits = search.rank(q, filt, k=5)
    if not hits:
        print(EMPTY)
        return
    print("离线 BM25 候选原文，相关性需核实，未生成结论。")
    for i, c in enumerate(hits, 1):
        print(f"\n[{i}] {search.cite(c)}\n{c.text}")


def main():
    cli = argparse.ArgumentParser(prog="python -m src.rag", description="中文 ESG 报告检索与问答")
    commands = cli.add_subparsers(required=True, dest="cmd")
    build = commands.add_parser("build", help="按 data/rag80.csv 增量构建 PostgreSQL 索引")
    build.add_argument("--code", help="仅导入指定证券代码")
    build.add_argument("--year", type=int, help="仅导入指定报告年")
    build.add_argument("--rechunk", action="store_true", help="在未上线的 MinerU 索引中离线重切片")
    build.add_argument("--ready-only", action="store_true", help="只导入已归档且完成 OCR 的报告")
    commands.add_parser("verify", help="重新打开原 PDF 核对评测页")
    commands.add_parser("usage", help="统计本地记录的百炼成功请求用量")
    for cmd, help_text in [("embed", "构建或续传文档向量"), ("eval", "评测检索，默认仅 BM25")]:
        sub = commands.add_parser(cmd, help=help_text)
        sub.add_argument("--models", nargs="+", choices=bailian.MODELS,
                         default=[bailian.DEFAULT] if cmd == "embed" else [])
    sub.add_argument("--cached-only", action="store_true", help="评测仅使用数据库中缓存的向量")
    if cmd == "eval":  # 循环结束后 sub 指向 eval 解析器
        sub.add_argument("--available-only", action="store_true",
                         help="小样本部署仅统计证据页已入库的题目")
    query = commands.add_parser("ask", help="基于报告提问")
    query.add_argument("question", help="中文问题，支持简称、代码和年份范围")
    query.add_argument("--company", nargs="+", help="限定公司简称或代码，覆盖自动识别")
    query.add_argument("--year", nargs="+", type=int, help="限定报告年份，覆盖自动识别")
    query.add_argument("--model", choices=bailian.MODELS, default=bailian.DEFAULT)
    mode = query.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="仅看 BM25 检索原文，不调用百炼")
    mode.add_argument("--rerank", action="store_true", help="在生成前调用百炼重排")
    args = cli.parse_args()
    if args.cmd == "build":
        return index.build(args.code, args.year, args.ready_only, args.rechunk)
    if args.cmd == "usage":
        return usage()
    search = Search()
    with closing(search.db):
        if args.cmd == "ask":
            ask(search, args)
        elif args.cmd == "embed":
            for model in args.models:
                bailian.embed_documents(search.db, model)
        elif args.cmd == "verify":
            evaluate.verify(search)
        else:
            evaluate.evaluate(search, args.models, args.cached_only, args.available_only)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError, RuntimeError) as error:
        sys.exit(str(error))
