# esg-rag · 上市公司年报财报问答（中文）

> **在线演示**：问答系统 **<https://caijing.daydayago.top>** —— 无需登录，检索恒经重排，每次回答附全过程面板。

面向上市公司年度报告（当前为物流快递行业 7 家公司 2020—2025 年报；ESG 语料已归档停用、数据保留可恢复）的本地研究问答系统：对固定的 20 家 A 股上市公司、2022—2025 四个报告年度共 80 份中文全文，提供带原文页码引用的检索问答、双切片策略配对评测与本机可选的实验同步。项目由爬虫、Python 检索服务（PostgreSQL 16 + pgvector）、MinerU 官方解析与百炼 OCR、Next.js 前台与管理后台组成，全部通过 Docker Compose 运行，除 Web 端口外不对外暴露任何服务。

- 仓库：<https://github.com/zhangxinyong12/esg-rag>
- 许可：代码 MIT；报告 PDF 版权归披露公司与巨潮资讯网，不随本仓库分发

## 界面预览

<p>
  <img src="docs/screenshots/landing.png" width="880" alt="公共落地页首屏" /><br />
  公共落地页：产品定位、功能亮点与收录范围，「进入问答系统」一键直达。
</p>

<p>
  <img src="docs/screenshots/qa-answer-citations.png" width="880" alt="问答回答与双引用卡片" /><br />
  问答示例：同一问题给出两条结论，各附逐字引文卡片，点击「PDF 第 33/34 页」直达原页核对。
</p>

<p>
  <img src="docs/screenshots/qa-rerank-panel.png" width="880" alt="全过程面板第④步重排" /><br />
  「查看全过程」面板第④步重排：qwen3-rerank 给出重排分，并与融合进入序逐条对照升降。
</p>

<p>
  <img src="docs/screenshots/qa-verification-footer.png" width="880" alt="全过程面板第⑤至⑧步与页脚" /><br />
  面板第⑤—⑧步（送入上下文、提示词、生成、逐字引用校验）与页面页脚。
</p>

## 架构

```
浏览器 ── 127.0.0.1:3000 ──> Next.js 前台/管理后台（唯一暴露端口）
                                │ 同源代理 /api/*
                                ▼
                        FastAPI (api, 内部网络)
                                │ 角色隔离凭据
                                ▼
              PostgreSQL 16 + pgvector (db, internal 网络)
                                ▲
   一次性作业（fetch/build/embed/eval/parse/ocr/experiment/sync）
                                │
                百炼（向量/重排/生成/OCR）、MinerU 官方 API
```

- **db**：pgvector 官方镜像，数据落在 `ESG_HOME`（默认 `./.rag/stack`），仅内部网络。
- **api**：检索、问答、引文校验、管理后台接口；无文件系统密钥之外的环境。
- **web**：Next.js，仅映射 `127.0.0.1:ESG_PORT`（默认 3000），浏览器不持有数据库与模型凭据。
- **jobs/fetch/parse/ocr/benchmark/sync**：按需运行的一次性作业（Compose profiles [tools]），不常驻。
- 密钥只通过根目录 `.env`（人工创建）与容器凭据目录注入，不进镜像、不进日志、不进 Git。

## 最短可执行路径

首次克隆后，在项目根目录依次执行（PowerShell 与 bash 通用，差异另行标注）：

```bash
# 1. 克隆
git clone https://github.com/zhangxinyong12/esg-rag.git
cd esg-rag

# 2. 生成配置：复制模板后编辑 .env，至少填入 DASHSCOPE_API_KEY
cp .env.example .env          # PowerShell: Copy-Item .env.example .env

# 3. 构建并启动（首次约数分钟；数据库自动初始化与迁移）
docker compose up -d --build
docker compose ps             # 期望 db/api/web 均 healthy
# api 无自身 build 配置，镜像由 migrate 服务构建并共享：
# api 代码变更后重建镜像用 docker compose build migrate（随后 up -d api）。

# 4. 最小样本：拉取 1 份公开 PDF 并建立索引（约 0.02—0.05 元模型费）
docker compose run --rm --no-deps fetch --code 000157 --year 2022
docker compose run --rm --no-deps jobs build --code 000157 --year 2022
docker compose run --rm --no-deps jobs embed

# 5. 提问（CLI 或打开 http://127.0.0.1:3000/qa）
docker compose run --rm --no-deps jobs ask "中联重科2022年如何监测三废、治理危废库的废气？"
```

Web 回答中的引用按钮会打开对应 PDF 物理页预览。空库或只有 1 份报告时，问答页示例会按实际收录范围展示。

需要管理后台（停启用报告、用量与缓存面板）时，在 `.env` 中设置 `ADMIN_PASSWORD`（经 compose 注入 api 服务），在 `http://127.0.0.1:3000/admin` 用该密码登录；会话为 HttpOnly、SameSite=Strict Cookie，8 小时失效。应急通道：密码未配置或需要临时授权时，可在服务器生成一次性登录码（10 分钟有效，粘贴到登录页同一个密码框即可，该命令只出现在本文档、不出现在页面）：

```bash
docker compose exec -T api python -m src.rag.admin     # 输出一次性登录码
# PowerShell 管道到剪贴板： docker compose exec -T api python -m src.rag.admin | Set-Clipboard
```

再次签发会废止之前未用的登录码。

## 前置条件

| 项 | 必需性 | 说明 |
|---|---|---|
| Docker Engine + Compose v2 | 必需 | 需支持 Linux 容器；Windows 建议 Docker Desktop + WSL2 |
| 百炼 API Key（`DASHSCOPE_API_KEY`） | 必需 | 北京地域；向量/生成/OCR 按公开原价计费，见 [费用](#费用与数据范围) |
| 磁盘空间 | 必需 | 最小样本 <100 MB；80 份全量原件约 5—15 GB（建议放数据盘） |
| MinerU API Token（`MINERU_API_TOKEN`） | 可选 | 仅官方精准解析（mineru 索引）需要 |
| 本机 Langfuse 实例 + 项目密钥 | 可选 | 实验同步与线上问答埋点（含成本子观测）；无凭据时两者自动关闭，问答与评测完全可用。成本展示还需在 Langfuse 设置录入模型单价，见 [docs/LANGFUSE.md](docs/LANGFUSE.md) |

宿主机无需安装 Node、Python 或 PostgreSQL；所有构建在容器内完成。

## 配置

复制 `.env.example` 为 `.env` 后按需填写。变量一览：

| 变量 | 必填 | 作用 | 获取入口 | 示例 |
|---|---|---|---|---|
| `DASHSCOPE_API_KEY` | 是 | 百炼向量/重排/生成/OCR 调用 | 阿里云百炼控制台（北京地域 API-Key） | `sk-…` |
| `ESG_PORT` | 否 | Web 端口，冲突时改 | 自定 | `3000` |
| `ESG_INDEX` | 否 | 当前索引：`baseline`（PDF 文本）/ `mineru`（结构切片）/ `family`（父子分块） | 自定 | `baseline` |
| `ESG_HOME` | 否 | 数据库、凭据目录、备份与实验输出位置 | 自定 | `./.rag/stack` |
| `MINERU_API_TOKEN` | 否 | MinerU 官方精准解析 | [mineru.net API 管理页](https://mineru.net/apiManage/docs) | `eyJ…` |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 否 | 本机 Langfuse 项目密钥，sync 实验同步与 api 线上问答埋点共用 | 自托管实例项目设置，见 [docs/LANGFUSE.md](docs/LANGFUSE.md) | `pk-lf-…` / `sk-lf-…` |
| `LANGFUSE_DOCKER_HOST` | 否 | 容器内访问 Langfuse 的地址（默认本机回环映射） | 自定 | `http://host.docker.internal:3001` |
| `LANGFUSE_TRACING_ENABLED` | 否 | 线上问答埋点开关：缺省启用，设为 `false`/`0`/`no`/`off` 关闭；密钥缺失时自动禁用 | 自定 | `false` |
| `LANGFUSE_OTLP_ENDPOINT` | 否 | api 上报埋点的 OTLP 基准地址；Compose 缺省指向 `host.docker.internal:3001`，改 Langfuse 端口时需同步调整 | 自定 | `http://host.docker.internal:3001/api/public/otel` |
| `DECOMPOSE_ENABLED` | 否 | 查询分解开关：范围解析后用 `qwen-flash` 拆子问题逐路召回；缺省启用，设 `false`/`0`/`no`/`off` 关闭（回退单路检索） | 自定 | `false` |
| `API_ORIGIN` | 否 | Web 代理的后端源覆盖（本地联调用）：缺省 compose 内 `http://api:8000`，宿主机直跑 api 时设为对应地址 | 自定 | `http://127.0.0.1:8100` |
| `ROUTING_SCORE_FLOOR` | 否 | 安全层分数门槛：召回融合最高分低于阈值即判超范围并返回客服话术（跳过重排与生成）；缺省 `0.016`（保守值，宁漏拦不误伤），`0` 关闭 | 自定 | `0.02` |
| `SITE_URL` | 否 | 对外访问地址，web 镜像构建期注入，决定 sitemap/robots/OG 绝对地址；公网部署应设为实际域名 | 自定 | `https://caijing.daydayago.top` |

安全约定：`.env` 与 `.rag/` 已在 `.gitignore` 与 `.dockerignore` 中排除，绝不提交或进入镜像；一次性登录码、访问令牌与完整配置不要粘贴到工单或聊天。多实例隔离见 [RAG.md](RAG.md) 的备份与恢复章节。

## 站点结构与 SEO

- `/`：公共落地页（静态生成），含 title/description/keywords/OG 元数据与 WebSite/WebApplication JSON-LD；内容区块覆盖产品定位、功能亮点、收录范围、公司覆盖列表与常见问题，「进入问答系统」按钮进入 `/qa`。
- `/qa`：问答应用（含「查看全过程」面板），全站公开可访问。
- `/sitemap.xml` 与 `/robots.txt`：公开页（`/`、`/qa`）列入 sitemap；robots 允许全部抓取，仅 `Disallow /api` 同源代理。绝对地址由 `SITE_URL` 决定：`web/Dockerfile` 构建参数注入，compose `build.args` 从 `.env` 透传（缺省 `http://127.0.0.1:3000`），sitemap `lastmod` 取固定内容日期而非构建时间。
- 关键词体系：核心词维护在 [web/lib/seo.ts](web/lib/seo.ts)；公司名×年度长尾词由 `web/scripts/generate-companies.mjs` 从 [data/metadata](data/metadata) 真实元数据交叉生成，人类可读清单见 [docs/SEO-KEYWORDS.md](docs/SEO-KEYWORDS.md)（登记表口径 2225 条，仅供所有者站外投放；站点公开承诺仅白名单口径：20 家公司 · 80 份报告 · 2022—2025 年度）。
- 公司覆盖清单 `web/lib/whitelist.generated.ts`（真实可查询口径，来自 `data/whitelist/000300.csv` × `data/rag80.csv`）在 `npm run build` 时（prebuild 钩子）自动再生成；元数据更新后重新构建并提交该文件即可。Docker 镜像构建上下文不含 `data/`，此时沿用仓库中已提交的清单。公开页面只使用白名单口径，登记表口径禁止出现在对外内容中。

## 费用与数据范围

- 语料范围：沪深 300 白名单内固定 20 家公司 × 2022—2025 报告年 × 各 1 份中文全文 = 80 份、5,577 物理页（清单 [data/rag80.csv](data/rag80.csv)，含巨潮来源与 SHA-256）。
- 模型费用按北京地域公开原价实报实销：全量 80 份仅建默认向量约 1.9 元；此前一次全流程（建库 + 三模型评测 + 问答调试）实测约 4.3 元。最小样本流程不到 0.1 元。以百炼账单为准，未抵扣免费额度。
- 公开仓库不含任何 PDF 原件、解析结果、题库金标或密钥；`data/raw/`、`.rag/` 不入库。`data/metadata/downloads_*.json` 等采集登记表在发布快照中剥离本机落盘路径（`saved_path`）字段，该字段仅登记信息，程序不消费。
- MinerU 官方解析每日按页数计优先级；解析包（ZIP + 校验清单）持久化在 `.rag/mineru/archives/`，百炼 OCR 结果按图像哈希缓存在 `.rag/mineru/ocr/`，重复运行不产生新请求。

## 检索与引用

- 先按公司、报告年、启停状态过滤，再混合召回：中文双字词 BM25（GIN 辅助）+ pgvector 1024 维 `qwen3.7-text-embedding` 精确余弦，两路各取前 60 项 RRF 融合。Web 问答在范围解析后先做**查询分解**：`qwen-flash` 拆解（3 秒超时、调用幂等最多尝试 3 次，最坏 3×3 秒后回退）把复合问题拆成单维度子问题并做同义扩展（口径映射年收入→营业收入、净收入→净利润），按子问题逐路召回后按块去重合并、保留最高分；失败/超时自动回退原始问题单路检索，`DECOMPOSE_ENABLED` 设 `false`/`0`/`no`/`off` 可关闭（缺省开）。重排候选池：单路检索 20 个，分解多路 60 个（`qwen3-rerank` 成本约 +0.008 元/次）；Web 问答恒启用重排，CLI 与评测经 `--rerank` 按需开启。
- 生成用 `qwen-flash`，仅输出能通过逐字引文校验的结论：分解场景按子问题取证、每个子问题最多两条（未分解仍每公司每年两条，比较类合计随组合数而定——如 2×2 组合共 8 条，facts 全局上限 12）；每条引用定位到报告名、公司、年度和 PDF 物理页，Web 内点击即预览原页。
- `/ask` 请求参数：`question`（必填）、`companies`/`years`（可选筛选）、`debug`（默认 false；true 时响应额外携带 `pipeline` 全过程对象——范围解析依据、三种召回分数、重排顺序对照、送入模型的块与完整提示词、LLM 原始返回、逐条引用校验结论及各阶段耗时；缓存命中会如实标注。debug 只增不改，检索与生成逻辑不受影响）。`rerank` 参数已移除：Web 检索恒经重排（extra=forbid 下传该字段会得到 422）。
- Web 端回答卡片下方有「查看全过程」面板：页面右上开关控制，默认开启、内容按第⓪—⑧步折叠展示；召回为空或证据不足时同样可打开，便于诊断问题。
- 检索语义详见 [RAG.md](RAG.md)。

## 流式回答

`POST /api/ask/stream` 返回 `text/event-stream`，把回答以打字机效果流式呈现（`/qa` 页面默认走此接口；POST 不能用 EventSource，前端以 fetch + ReadableStream 手动解析）。生成改为两阶段：**阶段一**完全复用 `/ask` 的管线与校验（逐字引文 + 原页复核零妥协，facts 未通过校验不展示），**阶段二**把已校验的编号 facts 交给 `qwen-flash`（`stream=true`）合成为连贯中文回答，句末以 `[n]` 标注事实编号，禁止输出 facts 之外的内容。如实说明：合成回答基于已校验事实生成，但合成文本本身没有事实性后置机器校验——模型改写仍可能引入表述偏差，重要信息请核对 PDF 原页。

- **事件序列**：`stage`（routing/scope/decompose/recall/rerank/context 各阶段完成时发，分解关闭时带 `skipped`）→ `citations`（校验通过的引用列表，编号即 1..N）→ `delta`（合成文本增量，多次）→ `done`（总耗时、合成用量、话术 message；`debug=true` 时附完整 `pipeline`）。失败发 `error`（中文错误）。路由拦截、证据不足等非流式路径不发 delta，以 `done.message` 送达，前端展示与旧接口一致。
- **缓存与用量**：合成结果与 facts 生成共用同一指纹缓存机制（`rag.model_cache`），命中时整段扫描后以单个 `delta` 一次性回放完整文本，不再调用模型；用量记入 `usage_log`（purpose=`synthesis`），Langfuse 新增「合成」`GENERATION` 子观测，成本照记（见 [docs/LANGFUSE.md](docs/LANGFUSE.md)）。
- **泄露防护随流式升级**：合成输出经缓冲滞后指纹扫描（[routing.LeakScanner](src/rag/routing.py)）——滚动缓冲保留最长指纹长度的尾部，指纹跨增量边界完整到达即切断，任何指纹片段都不会先于命中放行；命中后立即中止上游、以 `done(replaced=true)` 改发安全话术，命中与切断写入全过程面板第⑨步「合成回答」与 Langfuse `leak_filtered`。合成提示词为独立模板 `SYNTHESIS_PROMPT`，指纹表测试强制同步。
- **客户端断开**：代理透传浏览器中断信号，后端随即取消上游合成调用（连接关闭、不写缓存），并如实上报 `status=cancelled` 的 trace；后台完成但不再发送。
- **旧接口不变**：`POST /api/ask` JSON 接口原样保留（评测/CLI/缓存兼容），两接口共享同一条管线（`run_pipeline`）与全部缓存，`/ask` 不触发阶段二合成。
- **前端**：答案区以流式连贯回答为主体、光标闪烁；正文 `[n]` 为可点上标，点击平滑滚动到「参考来源」对应条目并高亮；参考来源为编号+公司+年份+页码链接的小字列表（点击开 PDF 原页预览），条目在对应 `[n]` 首次出现在流式文本中时渐入；管线进度条随 `stage` 事件实时点亮（完成打勾、进行中脉冲、未到置灰），debug 全过程面板仍在完成后展示；`error` 事件与非 200 响应渲染中文错误卡片并提供重试，连接中断按可重试错误处理。
- 本地联调可设 `API_ORIGIN` 覆盖代理后端源（缺省 compose 内 `http://api:8000`）；代理禁用了内置 gzip（会缓冲 SSE）。

## 安全层

商用 RAG 客服系统的标准防护分层——意图路由与泄露过滤是客服型检索产品的常规配置。本项目按同一架构实现（提示词虽开源，此层演示的是商用系统的防护设计），规则模式表、阈值与客服话术集中在 [src/rag/routing.py](src/rag/routing.py)，命中任意一层都返回专业口径的客服话术（说明助手定位与可答范围，不透露内部细节），判定结果如实落在全过程面板第⓪步「意图路由」与 [Langfuse metadata](docs/LANGFUSE.md)：

1. **第⓪步 意图路由（recall 之前）**：规则模式表匹配 meta/闲聊——提示词/系统指令探测、你是谁/怎么工作类询问、问候/致谢/道别及英文对应。命中直接返回客服话术并完全跳过 ①-⑧，零检索零模型调用；问候/致谢只整句命中，「你好，+ 真实问题」不受影响，常规问题显示「通过」并继续。
2. **召回后分数门槛（重排之前）**：召回融合后若最高 RRF 分低于 `ROUTING_SCORE_FLOOR`（缺省 `0.016`，`0` 关闭，见配置表）即判超范围，返回客服话术并跳过重排与生成——省时省费。RRF 融合分在域内/域外自然语言之间高度重叠，缺省因此保守取「任一通道都进不了前二」的 0.016：2026-12-23 本地栈 12 次真实采样（清单 [docs/routing-calibration.csv](docs/routing-calibration.csv)，9 例到达门槛层、3 例被范围解析先行拒绝）域内最低 0.0164、域外自然语言最高 0.0311，无一例触发，宁漏拦不误伤；生产部署可按自家召回分布经 env 上调，重调时在清单中追加采样行并同步守护测试（`CalibrationDataTests`）。
3. **生成后输出过滤（L2 防泄露）**：生成结果（facts 的 claim 与 message）用提示词指纹表扫描——指纹取自 PROMPT 模板的独特指令措辞（如「返回JSON」「ESG报告研究助手」，测试强制指纹与模板同步）——命中即整条响应替换为安全话术，面板⑦生成阶段标记「已拦截泄露」，被拦截的原始内容仍保留在面板中供核查。

## 两种切片与配对评测

- **A 结构切片**（`mineru` 索引）：MinerU 官方解析包重建标题路径、段落与表格；仅补识别缺文字的图表页。
- **B 父子分块**（`family` 索引）：同章节内沿原页合并父块（目标 1,600 字），子块（≤420 字、句边界重叠 60 字）参与排序，命中后回溯父块上下文，引用仍按物理页独立编号。
- 两臂共用同一批原件与问题、同一冻结协议（[src/rag/protocol.json](src/rag/protocol.json)，SHA-256 固定），检索、上下文预算、生成提示完全一致；已投用的 PDF 文本基线不参与混查。
- 实验逐题结果保存于 `ESG_HOME/results/experiments/<实验名>/`；`--rescore` 可在不重跑检索与生成的前提下按保存的原始输出离线重算指标。

## 评测

- **开发评测集**（[data/rag_eval.jsonl](data/rag_eval.jsonl)）：50 题单公司/跨年/跨公司，每题预先标注可回答的物理页与定位短语，`jobs verify` 重新打开 PDF 逐条核对。基线 BM25 + Qwen3.7 的 Recall@5/10 = 1.00/1.00、MRR 0.92（2026-12-21 实测，命令见 [RAG.md](RAG.md)）。
- **独立盲测集**：由独立标注会话拟写并封版（READY + SHA256SUMS 双重校验），评测端只把 `question` 交给被测系统，按 `id` 离线关联两组结果；证据不足题单独核查拒答，不计入召回分母。本轮 100 题（90 可答 + 10 证据不足），覆盖叙述、表格、跨页、跨年、跨公司、改述与证据不足七类。
- 无 Langfuse 凭据时以上评测全部可本地完成；同步是可选项。

## 文档地图

| 文档 | 内容 |
|---|---|
| [RAG.md](RAG.md) | 部署、导入、两种切片、评测与指标、备份恢复、运维与故障排查的完整操作手册 |
| [docs/LANGFUSE.md](docs/LANGFUSE.md) | 复用或自托管 Langfuse、创建项目密钥、同步与回读验证、401/连接失败排查 |
| [docs/CRAWLER.md](docs/CRAWLER.md) | 公告检索与 PDF 采集工具（独立使用，非问答必需） |
| [docs/SEO-KEYWORDS.md](docs/SEO-KEYWORDS.md) | SEO 关键词清单（核心词与公司×年度长尾词，由元数据自动生成） |

## 已知限制

- A 结构索引 80 份共 15,985 块，覆盖 5,555/5,577 页，22 页未成块；宝钢股份 2025 第 56 页图文混合可能漏少量正文，潍柴动力 2022 第 39 页相邻图题与正文关联有误——数字单位识别正确，仍应打开原页核对。
- 解析、切片、检索均可能出错：引用页正确不等于结论正确，重要信息请核对 PDF 原页。
- 本项目面向受信任的单机研究环境；多用户上线前需自行补齐 HTTPS、身份认证、限流与审计（见 [RAG.md](RAG.md) 运维章节）。
- 巨潮无官方开放 API，采集属礼貌抓取，服务端行为可能变化。

## License

代码以 [MIT](LICENSE) 协议开源；通过本项目下载的报告 PDF 版权归各披露公司与巨潮资讯网所有，不在 MIT 覆盖范围内，请遵守相关网站条款与法律法规。
