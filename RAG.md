# 中文 ESG 研究台

[研究问答](http://127.0.0.1:3000/) 与 [管理后台](http://127.0.0.1:3000/admin) 同源。Next.js 只代理允许的路由。FastAPI 在容器网络内调用 PostgreSQL 16、pgvector 0.8.2 与百炼。项目仅发布本机回环地址的 Web 端口，浏览器不持有数据库和模型凭据。

## 首次启动

需要启用 Linux 容器的 Docker Engine 与 Compose v2 或更新版本。宿主机无需安装 Node、Python 或数据库客户端。Windows 请在有充足空间的数据盘克隆项目并允许 Docker 访问目录。在项目根目录执行所有命令。

1. 首次配置可用 `Copy-Item .env.example .env -ErrorAction Stop`。已有 `.env` 请直接增补缺失字段，避免覆盖。`DASHSCOPE_API_KEY` 使用百炼北京地域密钥。只有官方精准解析作业需要 `MINERU_API_TOKEN`。请勿运行会打印完整配置或容器环境的命令。
2. `ESG_PORT` 默认 3000，冲突时改用空闲端口。`ESG_HOME` 默认 `./.rag/stack`，保存本项目的数据库、密钥目录、备份与评测输出。`ESG_INDEX` 初始设为 `baseline`。切换前请完成下方验收。
3. 执行以下命令。第一次启动会生成随机凭据，初始化应用、导入和迁移角色，按顺序运行有校验和的 SQL。空库页面会提示没有报告。若已导入，直接提问即可。

```powershell
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

管理员在本地项目终端执行下列命令，把剪贴板中的一次性登录码粘贴到登录页。其他平台也可仅执行管道左侧命令。再次签发会废止之前未用的登录码。登录码 10 分钟有效，服务端仅存摘要，会话使用 HttpOnly、SameSite=Strict Cookie，8 小时失效，退出时即时撤销。不要把登录码发给他人。

```powershell
docker compose exec -T api python -m src.rag.admin | Set-Clipboard
```

管理后台可按简称、代码、题名和报告年筛选，查看分块、向量覆盖、检索配置、成功调用用量与 Web 已引用页。停用保留报告和索引，从后续检索中排除该公告，普通用户同时失去该原件的预览权限。所有管理查询与写操作均在 API 复核会话。

## 首次导入与增量更新

[轻量清单](data/rag80.csv)锁定沪深 300 白名单中的 20 家、每家 2022 至 2025 四个报告年、每年 1 份独立中文全文，共 80 份 5,577 物理页。公告标题、封面、公司、报告期和正文均已核对，优先修订版，排除英文版、摘要、错期及重复文件。披露年份一般晚一年。公司如下。

中联重科、潍柴动力、格力电器、浪潮信息、金风科技、牧原股份、爱尔眼科、宝钢股份、中信证券、宇通客车、中国东航、圆通速递、贵州茅台、三峡能源、新华保险、工商银行、中国建筑、中远海控、金山办公、中芯国际。

原件按清单中的相对路径存放于 `data/raw/`。已有文件时可跳过下载。`fetch` 只从清单的巨潮地址补齐缺件，校验 SHA-256，遇到不一致会停止并保留原件。来源失效时需自行从公告页取得与清单一致的版本。首次示例只导入 1 份，去掉两个筛选参数即可扩展到全部 80 份。所有依赖服务就绪后运行一次性作业。

```powershell
docker compose run --rm --no-deps fetch --code 000157 --year 2022
docker compose run --rm --no-deps jobs build --code 000157 --year 2022
docker compose run --rm --no-deps fetch
docker compose run --rm --no-deps jobs build
docker compose run --rm --no-deps jobs embed
```

`build` 在事务内导入并重算全局文档频率。`embed` 默认只对缺失的 Qwen3.7 文档输入调用百炼，每批成功后持久化。两者均可重跑。正式使用前确认管理页启用报告的向量数等于分块数。索引不完整时 Web 明确提示错误。CLI 可在终端显示错误后返回标明来源的离线 BM25 候选。报告更新请用新公告和经复核的清单在独立部署中验证，避免覆盖旧原件。

## MinerU 精准解析与百炼 OCR

这一路径可直接从 PDF 构建独立索引，不依赖基线。解析仅限上述 80 份公开报告。首次上传前确认有权将文件交给对应服务。[MinerU 精准解析 API](https://mineru.net/apiManage/docs)的单文件上限为 200 MB、200 页，当前样本最大 123 页、约 80.06 MiB。文档注明每天 1,000 页最高优先级，按 5,577 页计约有 4,577 页会降低优先级。实际处理进度、剩余额度及费用以提供商账户为准。

```powershell
docker compose run --rm --no-deps parse --pilot
docker compose run --rm --no-deps parse
docker compose run --rm --no-deps parse --offline
docker compose run --rm --no-deps ocr --pilot
docker compose run --rm --no-deps ocr
docker compose run --rm --no-deps ocr --offline
docker compose run --rm --no-deps -e ESG_INDEX=mineru jobs build
docker compose run --rm --no-deps -e ESG_INDEX=mineru jobs embed
docker compose run --rm --no-deps -e ESG_INDEX=mineru jobs verify
docker compose run --rm --no-deps -e ESG_INDEX=mineru jobs eval --cached-only --models qwen3.7-text-embedding
```

- 官方接口按 `vlm` 请求中文、表格与公式，先验证单份，再以每批至多 10 份申请。只有固定的官方 API 携带鉴权头。上传、下载会话独立且不跟随重定向。批次记录位于 `.rag/mineru/batches/`，不保存签名链接。等待窗口结束可重跑 `parse` 接续查询，已下载的完整包会跳过。确认上传失败后可加 `--retry`。排队中的报告请勿重复提交。
- `.rag/mineru/archives/<公告ID>/<原件及配置摘要>/<结果摘要>.zip` 是完整原始结果包，旁边的 JSON 清单包含相对路径、原件摘要、配置、版本、页数、保存时间与校验值。保存前校验 ZIP、Markdown、结构化 JSON 和布局页序，以原子写入的清单标记完成。`parse --offline` 仅校验本地并重建缺失清单。损坏文件保留供诊断，可从备份还原或重新拉取对应结果。配置变化时单独存放新版。
- `.rag/mineru/ocr/` 独立存储百炼 [qwen3.5-ocr](https://help.aliyun.com/zh/model-studio/qwen-vl-ocr) 的逐图结果与逐份映射。按图像哈希、模型、提示词和参数复用，关联原包、图像文件、区域、图题和物理页。仅补识别缺文字的图表、带结构性图题的示意图或正文稀疏页的大图。过滤小图、空白和高熵照片，不保证识别所有图片。识别错误可能影响数字及单位，请复核 PDF。
- `layout.json` 中 `page_idx` 从 0 开始，页面展示、引用、评测统一加 1。切片保留标题路径、段落与同页上下文，表格展开合并单元格、按行断开，长表重复表头。版面识别可能错误归并跨页内容，原 ZIP 保留所有原始结构与图片，原 PDF 始终来自本地已校验清单。
- 解析、OCR、分块、向量互相独立。`jobs build --ready-only` 可在 `ESG_INDEX=mineru` 下只导入就绪报告，完成前保留基线运行。切片程序只读已有归档，暂存版本可用 `build --rechunk` 在事务中更新变动的分块，换模型只需 `embed --models ...`。全新部署首次测评若没有查询向量，请去掉 `--cached-only` 以生成并缓存。
- 基线表位于 `rag`，新版表位于 `mineru`，一次请求仅访问一个版本的报告与分块。文档向量按模型和完整输入摘要共用，问题向量另存。验收 80 份、向量完整、50 题指标及实体引文后，再将 `.env` 中的 `ESG_INDEX` 改为 `mineru`，执行 `docker compose up -d --no-deps --force-recreate api`。若验收未通过，保持 `baseline`。回切按相同步骤选择已验证过的版本。

## 检索和引用

```powershell
docker compose run --rm --no-deps jobs ask "贵州茅台2025年怎样利用酿酒副产物开发可降解包装材料？"
docker compose run --rm --no-deps jobs ask "格力电器2023年和2025年在废旧家电逆向物流回收上分别采取了什么办法？"
docker compose run --rm --no-deps jobs ask "2025年金风科技和三峡能源有哪些监测鸟类活动、预防鸟撞的措施？" --rerank
docker compose run --rm --no-deps jobs ask "如何保护生物多样性？" --company 三峡能源 --year 2025 --offline
docker compose run --rm --no-deps jobs usage
```

PostgreSQL 先过滤公司、报告年和启停状态。中文双字词频、数字和英文单词用于 BM25，GIN 辅助词项匹配。pgvector 对 1,024 维 `qwen3.7-text-embedding` 做精确余弦距离排序，按模型隔离。在当前规模下保留精确召回，应用取排序 ID 和候选正文。两路前 60 项按 RRF 融合，同页去重，按对比范围轮流取证。默认关闭 `qwen3-rerank`，开启后对至多 20 个候选重排。`qwen-flash` 生成基于片段的回答，仅展示来源及连续引文通过校验的结论。批注摘录可定位到报告名、公司、年度和 PDF 物理页。文本匹配不能代替人工判断结论是否准确。

## 两种分块的配对实验

A 读取 `mineru` 结构化语料。B 选择 `ESG_INDEX=family`，在同一报告、同一章节内沿原页片段合并父块，目标 1,600 字，上限 1,800 字。短章节在标题边界提前结束。子块长度最多 420 字，长段优先按句断开并重叠 60 字，表格按行分割并附带表头。报告、章节与物理页作为独立字段保留。子块参加排序，按父块 ID 去重后回溯同节上下文，各页使用单独引用编号。B 的父子索引依赖 A 的已验证归档，复用相同输入的向量。A、B 与已投用的 PDF 文本基线互不混查。

[冻结协议](src/rag/protocol.json)固定两个实验臂的语料、显式问题过滤、Qwen3.7、RRF 各路 60 项、关闭重排、前 10 个去重候选页、相同生成提示和 1,600 输出 Token 上限。以 `cl100k_base` 作为共同参考分词器，按完整证据 JSON 计数，最多 6,144 Token，不足以放入下一段时停止。实际百炼用量按服务端返回统计。生产文本基线保持原有 8 页提示。

```powershell
docker compose run --rm --no-deps -e ESG_INDEX=family jobs build
docker compose run --rm --no-deps -e ESG_INDEX=family jobs embed
docker compose run --rm --no-deps --entrypoint python jobs -m src.rag.experiment --offline
docker compose run --rm --no-deps --entrypoint python jobs -m src.rag.experiment --generate
docker compose run --rm --no-deps -e ESG_INDEX=family jobs ask "贵州茅台2025年怎样利用酿酒副产物开发可降解包装材料？"
```

开发阶段 A、B 可同时用 `build --ready-only` 导入同一就绪子集。实验检查公告、原件与解析包摘要、版本和启用状态。问题与用户明确提供的筛选条件是检索输入，证据定位语只在输出后评分。开发回归仅用 `data/rag_eval.jsonl`。缺件题标记为排除，不折算为正确拒答。完整语料验收前禁止独立盲测。

独立问答集仅从 `.rag/bench-blind-v1/` 只读挂载。使用前先核对 `READY` 中的 `sha256sums_sha256` 与 `SHA256SUMS` 文件哈希一致，再按清单逐文件校验，成功后代码才解析输入并运行 `docker compose run --rm --no-deps benchmark --generate`。缺少封印或校验不符时不执行。题目文件每组证据含多个等效备选页：组间全部满足、组内任一页即可，锚点同时核对文本与图中文字。实验记录位于 `.rag/stack/results/experiments/<实验名>/`。`run.json` 保存协议、语料、题集摘要及分组汇总，`A.jsonl` 与 `B.jsonl` 逐题存放候选、父块 ID、正文摘要、引用与评分。`--offline` 禁止联网请求百炼，仅复用已存问题向量；`--generate --offline` 还要求所有生成缓存完备。

- 指标按口径区分：检索 Recall@K、MRR 与页级命中只反映证据定位；回答引用覆盖（`answered`、`citation_page_recall`）与拒答核查（`refused`）反映生成行为。引用召回按独立证据组计分，组内任一等效页命中即满足，备选页不进分母。缺乏独立标准答案时不宣称回答准确率，模型概括需逐点人工复核时间、主体、指标与因果。
- 已保存的原始输出可离线重算：`docker compose run --rm --no-deps --entrypoint python jobs -m src.rag.experiment --rescore <实验名>` 只按逐题 ID、已存回答与证据组重算生成类指标，保留原检索分、时延与费用；加 `--full` 按父 ID、物理页与哈希重建候选后重算全部检索指标。结果写入 `<实验名>-rescore` 新目录，原目录不变。重算不访问模型、不产生费用。
- 本轮独立盲测校正汇总（100 题：90 可答 + 10 证据不足；评分代码区分检索、引用覆盖与拒答，不含答案准确率声明）：A、B 两臂均回答 87/90；引用证据组召回率均为 87.78%；完整引用组 A 72/90、B 71/90；证据不足题正确拒答 A 9/10、B 10/10；离线重放逐题一致。观察到的错误类型为匿名归纳，例如引用了正确原页却把多个项目的合计数归于单个项目、跨年题混用当年值与累计值。原始题目、答案与逐题记录不随开源仓库发布。
- 独立盲测的解析局限需随结果一并阅读：A 结构索引 80 份共 15,985 块，覆盖 5,555/5,577 页，22 页未成块；宝钢股份 2025 第 56 页图文混合可能漏少量正文；潍柴动力 2022 第 39 页相邻图题与正文关联有误——数字与单位识别正确，涉及结论仍应打开原页核对。冻结语料、切片与配置不再变动，不针对盲题调整检索。
- 生产检索回归单独记录：`docker compose run --rm --no-deps -T --entrypoint python jobs -m src.rag.experiment --baseline --offline` 复用缓存向量评估已上线的 PDF 文本基线，不与 A/B 混查。
- 小样本部署评测加 `--available-only`：`docker compose run --rm --no-deps jobs eval --cached-only --available-only --models qwen3.7-text-embedding` 只统计证据页已入库的题目，并在输出中注明实际口径。
- 本机 Langfuse 4.91.0 的可选同步仅连接本机回环映射（容器内默认 `host.docker.internal:3001`）。在根目录环境文件填写本项目专用 `LANGFUSE_PUBLIC_KEY` 和 `LANGFUSE_SECRET_KEY` 后运行 `docker compose run --rm --no-deps sync <实验名>`；校正版本用 `sync <实验名>-rescore`，身份与原名一致，分数按相同 ID 覆盖为校正值。同步主写入走 OTLP 接口，写入后按 traceId 回读确认，重跑跳过已确认的 span 并补齐缺失分数；输出区分新增发送、跳过与回读确认数。仅传不可逆摘要、分块策略、版本及数字指标，不发送原 PDF、问题或回答。无专用授权时同步在发起请求前退出，继续使用本地结果。部署与 401 排查见 [docs/LANGFUSE.md](docs/LANGFUSE.md)。

## 页级回归

在已导入全部 80 份的环境中执行。首次生成另两组对照向量会产生费用，新版默认只建 Qwen3.7。

```powershell
docker compose run --rm --no-deps --entrypoint python jobs -m unittest discover -s tests
docker compose run --rm --no-deps jobs verify
docker compose run --rm --no-deps jobs embed --models qwen3.7-text-embedding qwen3.7-text-embedding-flash text-embedding-v4
docker compose run --rm --no-deps jobs eval --cached-only --models qwen3.7-text-embedding qwen3.7-text-embedding-flash text-embedding-v4
```

[评测集](data/rag_eval.jsonl)含 30 道单公司单年、10 道跨年、10 道跨公司题。先读报告段落，再编写问题，预先指定每个被问及的公司和年度各一个能直接回答的物理页及短定位语。`verify` 重新打开 PDF，逐一核对 70 个定位语和索引块。检索仅使用问题，所有方案共用同一清单、分块、过滤和分组规则，评测不调用重排和生成。

按 `证券代码-报告年-物理页` 判定命中。每题 Recall@k 为前 k 个不同页命中的标注页数除以该题标注页数，MRR 为首个命中排名倒数的均值，未命中计零。均按 50 题宏平均。标注未穷尽所有可回答的页面，题目基于同一批报告且明确了公司和年份，得分仅反映这套有范围限制的页级检索。生成质量未做 50 题量化测评。

基线 PG 回归得到 9,243 块，5,404 个物理页有文本块，另 173 页无块。每个模型 9,242 个唯一向量，重复正文映射回全部块。

| 检索方式 | Recall@5 | Recall@10 | MRR |
|---|---:|---:|---:|
| BM25 | 0.9700 | 0.9900 | 0.8879 |
| text-embedding-v4 | 0.9300 | 0.9800 | 0.8799 |
| qwen3.7-text-embedding | 0.9900 | 1.0000 | 0.8917 |
| qwen3.7-text-embedding-flash | 0.9700 | 0.9700 | 0.8067 |
| BM25 + V4 | 0.9900 | 1.0000 | 0.9067 |
| **BM25 + Qwen3.7** | **1.0000** | **1.0000** | **0.9200** |
| BM25 + Flash | 0.9800 | 1.0000 | 0.9000 |

2026-12-21 基线建库、接口试用、评测和问答调试共收到 1,887 个成功响应，合计 11,502,849 Token。按北京地域[文本向量](https://help.aliyun.com/zh/model-studio/text-embedding-synchronous-api/)、[重排](https://help.aliyun.com/zh/model-studio/qwen3-rerank)与[生成](https://help.aliyun.com/zh/model-studio/model-pricing)公开原价估算 **4.322862 元**。实际扣费以账单为准，未抵扣免费额度或优惠。仅建默认模型文档向量约 1.88 元。

| 模型 | 输入 Token | 输出 Token | 单价（元/百万 Token，输入 / 输出） | 估算（元） |
|---|---:|---:|---:|---:|
| qwen3.7-text-embedding | 3,767,483 | 0 | 0.50 / — | 1.883742 |
| qwen3.7-text-embedding-flash | 3,767,519 | 0 | 0.125 / — | 0.470940 |
| text-embedding-v4 | 3,874,398 | 0 | 0.50 / — | 1.937199 |
| qwen3-rerank | 30,180 | 0 | 0.50 / — | 0.015090 |
| qwen-flash | 58,527 | 4,742 | 0.15 / 1.50 | 0.015892 |

## 运维

```powershell
docker compose stop
docker compose up -d
docker compose ps
docker compose logs --tail 60 api web
docker compose up -d --build
```

- `stop` 保留容器与数据。`down` 移除项目容器和网络，项目绑定的文件仍在磁盘上。请勿执行清卷或删除数据目录的命令。升级前先备份，核对镜像摘要、锁文件及新增的 `migrations/*.sql`，再执行构建启动。迁移以事务和校验和保护历史文件，禁止原地改已应用的 SQL。生产环境建议先在隔离副本演练升级。
- 数据服务仅连接内部网络。引导作业首次设置扩展和角色，迁移以 `esg_migrator` 运行。`esg_loader` 负责导入，`esg_app` 只能查询、更新报告启停、维护管理会话、使用量和必要缓存。容器用不同的凭据目录。前端与解析作业没有数据库凭据。
- 只有 Web 映射至本机。此部署面向受信任的单机研究环境，读者可提问并下载已启用的原件。多用户上线前应接入 HTTPS、组织身份与资源授权，设置安全 Cookie、域名和同源规则、用户级限流、费用预算、审计与密钥托管，评估报告访问和模型数据合规，并单独规划数据库高可用。不要直接把本机端口转发到互联网。

### 备份和隔离恢复

先暂停写入任务。以下示例以默认的 `ESG_HOME` 为准，使用独立文件名防止覆盖旧备份。备份包含非公开报告正文、模型缓存与索引，按原件同等级保护。`.rag/mineru/` 整体备份包括完整 ZIP、描述清单、批次和图片识别数据。另行备份 `data/raw/` 与清单。数据库逻辑备份无需复制运行中数据目录。凭据应在受控环境单独托管。

```powershell
docker compose exec -T db pg_dump -U postgres -d esg -Fc --exclude-table-data=rag.admin_tokens -f /backups/research.dump
docker compose exec -T db pg_restore --list /backups/research.dump
```

恢复演练使用新的 Compose 项目名、全新的 `ESG_HOME` 和数据库名。注意：`docker-compose.yml` 顶层 `name: esg-rag` 固定了项目名，目录名不会改变它——把仓库复制到其他目录做隔离部署时，必须始终加 `-p <新项目名>`（命令行 `-p` 优先于 `name:` 字段），否则 `up`/`down` 会作用到与主部署相同的容器与端口，造成误停或误删。以下命令在单独终端中执行，先确认目录与端口没有被使用。只在该终端内设置变量，避免指向在线实例。

```powershell
$env:COMPOSE_PROJECT_NAME='esg-rag-restore'
$env:ESG_HOME='./.rag/restore'
$env:ESG_PORT='3021'
docker compose up -d --build migrate
docker compose wait migrate
Copy-Item .rag/stack/backups/research.dump .rag/restore/backups/
docker compose exec -T db createdb -U postgres esg_restore
docker compose exec -T db pg_restore -U postgres --exit-on-error --single-transaction -d esg_restore /backups/research.dump
docker compose exec -T db psql -U postgres -d esg_restore -c "SELECT count(*) FROM rag.reports"
docker compose exec -T db psql -U postgres -d esg_restore -c "SELECT count(*) FROM mineru.reports"
```

若需将该隔离实例作为恢复后的服务，先确认只有该实例的数据库在运行，保留其初始空库，再启动并核对网页和引用。源项目继续保持原状。

```powershell
docker compose exec -T db psql -U postgres -d postgres -c "ALTER DATABASE esg RENAME TO esg_initial"
docker compose exec -T db psql -U postgres -d postgres -c "ALTER DATABASE esg_restore RENAME TO esg"
docker compose up -d --build
```

### 故障排查

- 端口被占用时只改该项目 `ESG_PORT`。数据库未就绪时检查磁盘空间、绑定目录权限和 `docker compose logs --tail 50 db migrate`。旧目录对应的随机凭据必须成套保留，切勿用新凭据覆盖旧集群。
- 加载不到 PDF 时检查相对路径、物理页和 SHA-256。未收录、越界或停用的文件不可从普通会话打开。物理页码可能与报告印刷的页码不同。
- 模型接口异常时核对北京地域权限、账号额度和网络。更新 `.env` 后重建对应容器。请求按退避策略处理限流，导入按已完成的文本摘要续跑。不要将含访问令牌、一次性码、签名地址或完整配置的输出粘贴到工单。
- `parse` 或 `ocr` 返回码 2 表示仍有报告缺少可用数据。查看本次输出的剩余数，稍后重跑同一命令。不要在有任务仍操作原包时恢复文件或切换版本。`.rag/stack/results/` 保留逐题前 10 页和得分，按索引版本区分。
