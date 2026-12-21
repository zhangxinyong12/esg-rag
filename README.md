# esg-rag

A 股上市公司 ESG 报告公开爬虫：从巨潮资讯网按披露年份检索 ESG/可持续发展/社会责任报告公告，下载 PDF 原件并落结构化元数据。内置沪深 300 白名单模式，开箱即可拉取沪深 300 成分股近三个报告期（披露年 2023/2024/2025，对应 2022/2023/2024 报告期）的报告语料。

## 项目定位

本项目聚焦 **ESG 叙述性问答**（RAG），用于理解战略、措施、风险与治理，支持跨公司、跨年对比。首版已用沪深 300 白名单内 20 家公司、2022—2025 四个报告年的 80 份中文全文跑通。精确数值及复杂表格请核对原页。下方采集说明保留早期三年批次的统计口径。

## 中文问答

前台使用 Next.js，管理后台与研究问答共用本机入口。Python 服务、PostgreSQL 和 pgvector 都由 Docker Compose 运行。[部署、导入、评测、备份与管理](RAG.md)列出了完整操作。

```bash
# 全新安装先按 .env.example 配置 .env。已有配置请保留。
docker compose up -d --build
docker compose run --rm --no-deps jobs ask "贵州茅台2025年怎样利用酿酒副产物开发可降解包装材料？"
```

打开 [研究问答](http://127.0.0.1:3000/) 或 [管理后台](http://127.0.0.1:3000/admin)。空库启动后请先按部署文档导入原件并建立索引。下文保留独立采集工具的用法。

## 安装

```bash
pip install -r requirements.txt   # 仅 requests + xlrd（xlrd 供 cons 子命令解析 .xls）
```

Python ≥ 3.9，Windows / macOS / Linux 均可。

## 快速开始

```bash
# 1. 按披露年份抓取全市场公告列表元数据（巨潮标题检索，自动去重）
python src/crawler/cninfo_esg_crawler.py list --years 2023 2024 2025

# 2. 拉取指数成分股白名单（默认沪深300，生成 data/whitelist/000300.csv）
python src/crawler/cninfo_esg_crawler.py cons --index 000300

# 3. 白名单全量下载（约 846 份，支持断点续跑，重跑自动跳过已下载文件）
python src/crawler/cninfo_esg_crawler.py download --year 2025 --all --stocks data/whitelist/000300.csv

# 3'. 或只下载少量样本试试水
python src/crawler/cninfo_esg_crawler.py download --year 2025 --limit 3
```

全量语料约 5~15GB，建议用 `--out` 把 PDF 落到数据盘（元数据 JSON 始终写在仓库 `data/metadata/` 下），并可用 `--workers` 并发提速（默认 2，保守值；遇 403/429/反爬页会自动降为并发 1、间隔 3s）：

```bash
python src/crawler/cninfo_esg_crawler.py download --year 2025 --all --stocks data/whitelist/000300.csv --out D:/esg-rag/data/raw --workers 4
```

所有子命令支持 `--help`；`--interval` 控制请求间隔（默认 1 秒，约 1 req/s）。

## 数据说明（2026-12-21 实测）

关键词：可持续发展报告 / ESG报告 / 社会责任报告 / 环境、社会及管治 / 环境、社会及治理 / 环境、社会与治理，标题匹配、按公告 ID 去重。

| 披露年 | 报告期 | 全市场报告类公告 | 全市场公司数 | 沪深300 白名单命中 |
|---|---|---|---|---|
| 2023 | 2022 | 1,926 | 1,795 | 278 份 / 239 家 |
| 2024 | 2023 | 2,345 | 2,157 | 282 份 / 243 家 |
| 2025 | 2024 | 2,526 | 2,306 | 286 份 / 238 家 |
| 合计 | — | 6,797 | — | **846 份** |

> 注：本次发布随附的 `downloads_*.json` 登记了截至 2026-12-21 的实际下载进度——2023 披露年已全量拉取（278/278），2024 披露年 280/282，**2025 披露年批次未拉取**。需要补全的用户用同一命令续跑即可（断点续传，自动跳过已下载部分）：
>
> ```bash
> python src/crawler/cninfo_esg_crawler.py download --year 2024 --all --stocks data/whitelist/000300.csv --out D:/esg-rag/data/raw
> python src/crawler/cninfo_esg_crawler.py download --year 2025 --all --stocks data/whitelist/000300.csv --out D:/esg-rag/data/raw
> ```

- 披露公司数逐年上升（1,795 → 2,157 → 2,306 家）。2025 报告期**并非全市场强制披露**——交易所《可持续发展报告指引》强制主体（约 450 家）从 2026 年披露的 2025 报告期才开始，届时量级应显著跃升。
- 同一公司同一年可能有中英文两版、修订版，公告数略大于公司数。
- 样本核验：全为真 PDF（`%PDF` 文件头），0.6MB~47.6MB 不等；存在少量**图片型/扫描件**（启发式：无 `/Font` 对象、纯 JPEG 流），OCR 需求占比以实际下载后的登记元数据为准。

## 产出文件

| 路径 | 内容 | 入库 |
|---|---|---|
| `data/whitelist/<指数>.csv` | 成分股名单（代码,简称） | 是 |
| `data/metadata/esg_announcements_<年>.json` | 全市场公告列表（含报告本体标记 `is_report`、报告期、关键词命中） | 是 |
| `data/metadata/downloads_<年>.json` / `download_failures_<年>.json` | 下载登记 / 失败清单（以公告ID为键，保存 公告ID↔文件名 回溯映射与实际落盘路径 `saved_path`） | 是 |
| `data/metadata/<指数>_stocks.json` | 白名单元信息（来源 URL、调样日、成分明细） | 是 |
| `<out>/<披露年>/<文件名>.pdf` | PDF 原件（支持重跑续传；默认 `data/raw/`，大语料建议 `--out` 指到数据盘） | 否（gitignore） |

PDF 文件命名规则：`<公司简称>_<股票代码>_<披露年份>_<标题精简>.pdf`，例如 `格力电器_000651_2025_2024年度ESG报告.pdf`。标题自动去掉「关于发布/披露…的公告」包装语并清洗 Windows 非法字符，总长控制在 120 字符内；同目录重名时追加公告ID后 6 位保证唯一；公司简称缺失时代码占位并在登记表标记 `name_pending`。

## 数据源与接口要点

- 公告检索：`POST http://www.cninfo.com.cn/new/hisAnnouncement/query`。`searchkey` 为标题分词匹配；`column=szse` 覆盖沪深京三市；`seDate` 过滤披露日期；`pageSize` 上限 30。请求需先访问检索页取得会话 Cookie 并带 `X-Requested-With` 头，参数按浏览器顺序发送，否则服务端会静默返回 0 条（脚本内置健全性检查与重试）。
- PDF 直链：`http://static.cninfo.com.cn/<adjunctUrl>`。
- 成分股名单：中证指数官网文件 `oss-ch.csindex.com.cn/.../autofile/cons/<指数>cons.xls`（老式 xls，需 xlrd；akshare 同功能接口走的旧域名已 403）。

## 已知限制

- `searchkey` 是分词匹配，宽词（如"责任报告"）会混入保荐工作报告等噪音；本脚本限定 6 个报告名关键词并用标题正则剔除治理文件（制度/细则/委员会公告等）。
- 少量命名变体未覆盖，约 1-3% 漏检（如金融业「环境信息披露报告」）。
- 扫描件判定是启发式，精确比例需下载后用解析器确认。
- 巨潮无官方开放 API，属公开页面的礼貌抓取；服务端行为可能随时间变化。

## 使用须知

- 默认限速约 1 req/s，请勿调高频率对网站施压。
- 本项目仅供学习与研究。
- 报告版权归各披露公司及巨潮资讯网所有，使用下载数据时请遵守相关网站条款与法律法规。

## License

代码以 MIT 协议开源（见 [LICENSE](LICENSE)）；通过本工具下载的报告 PDF 版权归各披露公司与巨潮资讯网，不在 MIT 覆盖范围内。
