# Langfuse 集成（可选）

本项目与**你自己的本机 Langfuse 实例**的集成有两部分，均完全可选：线上问答埋点（每次 `/ask` 上报一条 trace，用于观测线上问答质量与成本）与已冻结实验的脱敏摘要同步（用于在 Langfuse 界面查看配对实验）。两者共用同一对项目密钥；没有 Langfuse 时，问答与评测照常进行——埋点自动禁用并告警一次，同步保留本地结果。

- 密钥只从根目录 `.env`（人工创建）读取并经 Compose 注入：`api` 服务消费 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`、`LANGFUSE_TRACING_ENABLED` 与 `LANGFUSE_OTLP_ENDPOINT`，`sync` 服务消费 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY` 与 `LANGFUSE_DOCKER_HOST`；均不进前端、镜像、构建参数与 Git。
- 默认目标为本机回环映射：宿主机 `http://localhost:3001`，容器内 `http://host.docker.internal:3001`。不会默认上报云端。
- 项目不包含、不启动、不声明所有权于任何 Langfuse 部署；实例由你自己运行。

## 线上问答埋点

`api` 服务把每次 `/ask` 请求经裸 OTLP HTTP 接口上报为一条名为 `ask` 的 trace（复用实验同步的写入模式，无 SDK 依赖）：

- **input**：问题原文与解析出的公司×报告年 scope。
- **output**：回答 message 与 facts 摘要（claim、公司、年度、PDF 物理页）。
- **metadata**（`langfuse.trace.metadata.*`，界面可过滤）：索引名、结果状态（`ok` / `no_facts` / `empty_recall` / `no_reports` / `scope_error` / `too_many_combos` / `upstream_error` / `busy` / `routed_meta` / `off_scope` / `leak_filtered`；流式问答另有 `cancelled`——客户端断开中止上游）、总耗时、第⓪步路由、查询分解与 8 个阶段耗时、向量/重排/生成的缓存命中与 token 用量、召回候选总数（分解多路为去重合并后候选数，`recall.runs` 记录路数）与重排候选数、安全层判定（`routing_route` / `floor_triggered` / `leak_filtered`，见下节）、查询分解子问题数组（`sub_queries`）与回退标记（`decompose_fallback`，触发才出现；分解提示词为代码常量 `DECOMPOSE_PROMPT`，不进 payload）。
- **子观测（成本）**：trace 下随流水线附带至多四条 `GENERATION` 类型子观测——嵌入 / 重排 / 生成 / 合成（`synthesis`，仅流式问答 `/api/ask/stream` 的阶段二合成会产生），各带模型名（`gen_ai.request.model`）与结构化用量（`gen_ai.usage.input_tokens` / `gen_ai.usage.output_tokens` / `gen_ai.usage.total_tokens`）及阶段时长。Langfuse 成本引擎只认 GENERATION 观测上的结构化用量；缓存命中的阶段没有本次用量，也就没有对应子观测。
- **隐私边界**：不上报候选块正文、引文原文、prompt 与模型原始返回，只含问题、解析范围、上述摘要字段与子观测中的模型名/数值用量；密钥不进日志。
- **隔离保证**：上报在响应返回后的后台线程进行，3 秒超时即弃，任何失败只记一条 `uvicorn.error` 日志——埋点的可用性与问答完全无关。密钥缺失或端点非法时自动禁用并告警一次（每进程一条）。

配置变量：

| 变量 | 缺省 | 说明 |
|---|---|---|
| `LANGFUSE_TRACING_ENABLED` | 启用 | 设为 `false`/`0`/`no`/`off` 显式关闭；留空或其他值均视为启用 |
| `LANGFUSE_OTLP_ENDPOINT` | `http://127.0.0.1:3001/api/public/otel` | OTLP 基准地址（自动追加 `/v1/traces`）；Compose 为 api 注入 `http://host.docker.internal:3001/api/public/otel`，修改 Langfuse 端口时同步调整 |

启用：`.env` 填入密钥后 `docker compose up -d api`（环境变量随容器注入，无需重建镜像）。真实密钥不进仓库；`.env.example` 仅含空占位与说明。真实端到端验证需一个可写的 Langfuse 实例：发起一次 `/ask` 后，在界面 Traces 页按 `langfuse.trace.metadata.status` 过滤核对 `ask` trace 的 input/output/metadata 与三条子观测。

### 安全层路由与过滤的 trace 字段

安全层（意图路由、分数门槛、输出过滤，见 README「安全层」）的判定与拦截复用既有 `try/finally` 上报路径：路由/拦截发生时 `ask` trace 照常上报，`GENERATION` 子观测与成本计算不受影响。相关 metadata 字段：

| 字段 | 取值 | 含义 |
|---|---|---|
| `routing_route` | `pass` / `safe_reply` | 第⓪步意图路由判定：`safe_reply` 表示命中 meta/闲聊规则，直接返回客服话术（status 同步为 `routed_meta`，trace 无 ①-⑧ 各阶段耗时）。 |
| `floor_triggered` | `true` / `false` | 召回后分数门槛判定：`true` 表示召回融合最高分低于 `ROUTING_SCORE_FLOOR`，判超范围并返回客服话术（status `off_scope`）——重排与生成被跳过，该 trace 只有嵌入子观测、没有重排/生成子观测。 |
| `leak_filtered` | `true`（触发才出现） | 生成后输出过滤触发：输出含提示词指纹，整条响应替换为安全话术（status `leak_filtered`）。生成子观测与 token 用量照常存在，成本如实计入。 |

三个字段均为过滤值：未执行到对应判定时不出现（如 `routed_meta` 的 trace 没有 `floor_triggered`）。



### 成本展示的两个前提

界面上的 Model costs / cost breakdown 不是自动出现的，需要同时满足：

1. **埋点带结构化用量**（本项目已实现）：`ask` trace 下的 GENERATION 子观测携带 `gen_ai.request.model` 与 `gen_ai.usage.*`。
2. **Langfuse 设置里录入模型单价**：Settings → Model Management（或 LLM Connections / 自定义模型）按实际单价添加本项目用到的模型，模型名必须与 `gen_ai.request.model` 完全一致（当前为 `qwen-flash`、`qwen3.7-text-embedding`、`qwen3-rerank`）。成本在摄入时按当时已录单价计算；未录单价的模型成本为 $0，且历史 trace 不按新单价回溯重算。

只做①不做②时，trace 有用量明细但 Model costs 仍为 $0.00。

## 复用已有实例

1. 在实例中新建（或复用）一个专用项目，例如 `esg-rag`。不要把个人或生产项目的密钥用于实验同步。
2. 项目设置 → API Keys → Create new API keys，得到一对仅显示一次的公钥/私钥（形如 `pk-lf-…` / `sk-lf-…`）。
3. 写入项目根目录 `.env`（该文件在 `.gitignore` 中，不会被提交）：

   ```bash
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   # 容器内访问宿主机 Langfuse 的地址；端口映射不是 3001 时一并修改
   LANGFUSE_DOCKER_HOST=http://host.docker.internal:3001
   ```

4. 运行同步并核对回读统计：

   ```bash
   docker compose run --rm --no-deps sync <实验名>            # 例：dev-9771016344-a1a68c8d38-b8456210-qa
   docker compose run --rm --no-deps sync <实验名>-rescore    # 校正版本，覆盖同一批 ID 的分数
   ```

   成功输出形如 `span 新增发送 N 条，跳过服务端已确认 0 条，回读确认 N/N 条`、`得分回读确认 M/M`。重复执行同一命令：已确认的 span 跳过发送，分数按相同 ID 覆盖，不产生重复数据。实验目录不存在 `rescore` 标记却带 `-rescore` 后缀、或校正来源与目录不一致时，同步会拒绝执行。

## 自托管部署（没有实例时）

参考[官方 Docker Compose 指南](https://langfuse.com/self-hosting/deployment/docker-compose)。要点：

1. `git clone https://github.com/langfuse/langfuse.git` 后，在 `langfuse/` 内直接使用仓库提供的 `docker-compose.yml`（已包含 postgres、clickhouse、redis、minio、worker、web 及健康检查），按其 `.env.example` 生成密钥变量（`NEXTAUTH_SECRET`、`SALT`、`CLICKHOUSE_PASSWORD` 等，官方文档给出生成命令）。
2. 版本：本项目实测于 Langfuse **4.91.0**。建议固定镜像 tag 并阅读主版本升级说明，避免跟随浮动标签。
3. 端口：官方默认映射宿主机 3000。若与本项目 Web 端口冲突，改宿主机映射为 `3001:3000`（容器内仍是 3000），并保持 `LANGFUSE_DOCKER_HOST` 一致；两端口的含义不同——宿主机浏览器用 `localhost:<映射端口>`，本项目容器用 `host.docker.internal:<映射端口>`。
4. 网络区别：Docker Desktop（Windows/macOS）容器内可直接解析 `host.docker.internal`；Linux Docker Engine 需在**本项目** compose 中为 sync 服务追加 `extra_hosts: ["host.docker.internal:host-gateway"]`，或把 `LANGFUSE_DOCKER_HOST` 设为宿主机在 docker 网桥上的地址（常见 `http://172.17.0.1:3001`）。
5. 数据持久化由官方 compose 的命名卷承担，备份与迁移按官方文档操作；本项目不绑定任何特定卷或目录。

## 验证

- 健康与连通（不需要密钥）：

  ```bash
  curl -s http://localhost:3001/api/public/health
  docker compose run --rm --no-deps --entrypoint python sync -c \
    "import requests; print(requests.get('http://host.docker.internal:3001/api/public/health', timeout=5).status_code)"
  ```

  第二条期望输出 `200`，证明容器到宿主机的网络路径可用。
- 授权与写入：对一个已完成的实验运行同步，出现回读统计即为写入并被服务端确认；在 Langfuse 界面 Experiments / Traces 页按 `esg-dev-<题集摘要>` 数据集名核对实验与得分。重跑同一命令，`跳过服务端已确认` 应等于全部 span 数。
- 隐私边界：同步载荷只含题与原文的 SHA-256 摘要、分块策略、协议版本和数值指标。可在 `sync` 服务的输出或 Langfuse 界面核对不含任何原文、问题文本、PDF 或路径。

## 常见问题

| 现象 | 原因与处理 |
|---|---|
| trace 的 Model costs 显示 $0.00 | 见上文「成本展示的两个前提」：需埋点子观测与已录模型单价同时满足；只录单价不会对历史 trace 回溯计价。 |
| 日志出现 `langfuse 埋点发送失败` 或 `langfuse 埋点被拒 HTTP …` | 上报失败只记日志，不影响问答。检查实例是否启动、`LANGFUSE_OTLP_ENDPOINT` 的端口映射与密钥是否属于该项目；容器内地址应为 `host.docker.internal` 口径。 |
| HTTP 401/403 | 密钥错误、已轮换或属于其他项目。核对 `.env` 中两个键无引号、无空格、无换行残留；轮换后更新 `.env` 并重跑（重跑按 ID 覆盖，不产生重复）。 |
| `Connection refused` / 超时 | 实例未启动、端口映射不一致或防火墙拦截。先跑上面两条健康检查；Linux 见 `host.docker.internal` 说明。 |
| 容器内 200、宿主机打不开 | Langfuse 仅映射在 `127.0.0.1`；这是安全的默认，浏览器访问 `http://localhost:3001` 即可。 |
| `LANGFUSE_HOST 必须是不带路径的 http(s) 本机地址` | 变量带了路径或协议不合法；只填 `http(s)://主机:端口`。 |
| `回读未确认 <traceId>` | 写入已被接受但异步摄取延迟或队列异常。稍后重跑同一命令即可按 ID 补齐；持续失败检查服务端 worker 日志。 |
| 得分“已发送不可验证” | 部分得分未在重试窗口内回读到。重跑同步只会补齐缺失项，不会重复。 |
| 同步要求“语料完备” | 仅完整 80 份语料、无排除题的实验可同步；开发子集结果保留在本地。 |
