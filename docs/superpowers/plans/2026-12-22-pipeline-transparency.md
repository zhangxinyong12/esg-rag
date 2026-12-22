# 问答全过程面板（Pipeline Transparency）实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `/ask` 增加 debug 模式，响应携带 RAG 全链路 `pipeline` 对象（8 步中间产物），前端新增可展开「查看全过程」面板。

**Architecture:** 新增 `src/rag/pipeline_trace.py`（PipelineTrace 收集器）；`search.py` 各阶段向 trace 写入中间产物并透传三种检索分数；`api.py` 依据 debug 组装响应（含 EMPTY 与 503 路径）；web 新增 PipelinePanel 组件并在 0 卡片时也渲染。

**Tech Stack:** Python / FastAPI / pytest；Next.js / TypeScript / npm typecheck。

**Spec:** `docs/superpowers/specs/2026-12-22-pipeline-transparency-design.md`（本计划从该 spec 出发，执行者两者一起读；两文档随 Task 0 入库）

## Global Constraints

- `debug=false` 时响应与现状完全一致：不出现 `pipeline` 键。
- debug 不得改变检索参数与生成逻辑（spec 反目标：面板展示的必须是没有面板时的真实过程）。
- 分数保留 4 位小数；召回候选展示前 20 条、每条文本截断 200 字。
- 不重建/重启主栈容器；不改 `.env`、`.rag/stack`、Langfuse；测试一律不调用收费 API（沿用现有测试对 bailian 的 mock 方式）。
- 遵循仓库现有代码风格；必要注释解释原因（中文）。
- 在特性分支上工作（Task 0），不推送远端。

## Review Focus

1. 422（组合超限）响应无 pipeline 且其余结构不变 → Task 3 `test_ask_too_many_combos_no_pipeline`
2. `debug=false` 响应无 `pipeline` 键 → Task 3 `test_ask_without_debug_omits_pipeline`（既有 35 例全绿兜底兼容性）
3. 召回为空/范围内无报告：200 且 `pipeline` 的 scope/recall 阶段真实 → Task 3 `test_ask_empty_recall_carries_pipeline`
4. 重排关闭：`rerank.enabled=false`，无伪造分数 → Task 2 `test_pipeline_rerank_disabled`
5. family 上下文预算截断的丢块出现在 `context.dropped` → Task 2 `test_pipeline_context_budget_drops`

---

### Task 0: 特性分支与文档入库

**Files:** 无代码改动。

- [ ] 从 master 建分支 `feature/pipeline-transparency`
- [ ] 提交 spec 与本计划两份文档：`git commit -m "docs: 问答全过程面板设计与实现计划"`

### Task 1: 检索分数透传

**Files:**
- Modify: `src/rag/search.py`（召回 SQL 与 `fuse`，约 search.py:100-141 一带）
- Test: `tests/test_pipeline_scores.py`（新建）

**Interfaces:**
- Produces: 检索命中记录增加 `scores` 字段 `{"bm25": float|None, "dense": float|None, "rrf": float}`（某一路无命中时该分量为 None）；`fuse` 输出顺序语义不变。

- [ ] **Step 1: 写失败测试**（用合成命中数据直接调用 `fuse` / 召回纯函数，不连库）

```python
def test_fuse_keeps_three_scores():
    hits = fuse([bm25_only_hits, dense_only_hits])  # 沿用现有测试的构造方式
    assert all("scores" in h and {"bm25","dense","rrf"} <= set(h["scores"]) for h in hits)
    assert all(h["scores"]["rrf"] > 0 for h in hits)
```

- [ ] **Step 2: 运行确认失败**：`python -m pytest tests/test_pipeline_scores.py -v` → FAIL（KeyError: scores）
- [ ] **Step 3: 实现**：召回 SQL 带出 BM25 分与稠密距离；`fuse` 计算 RRF 时保留三值，写入命中 `scores`，rrf 保留 4 位小数
- [ ] **Step 4: 运行通过** + 既有检索相关测试不回归（`python -m pytest tests/ -k "search or fuse or retrieve" -v`）
- [ ] **Step 5: Commit**：`git commit -m "feat: 检索命中透传 bm25/dense/rrf 三种分数"`

### Task 2: PipelineTrace 收集器与 search.py 埋点

**Files:**
- Create: `src/rag/pipeline_trace.py`
- Modify: `src/rag/search.py`（scope/embed/recall/rerank/context/prompt/generate/verify 各阶段）
- Test: `tests/test_pipeline_trace.py`（新建）

**Interfaces:**
- Consumes: Task 1 的 `scores` 字段。
- Produces:
  - `class PipelineTrace`：`stage(name: str)` 上下文管理器（记录该阶段耗时 ms）；`set(name: str, **fields)`；`to_dict() -> {"version": 1, "stages": {...}}`。
  - search 主路径接受可选参数 `trace: PipelineTrace | None`；`None` 时行为与现状一致（现有测试即回归证明）。
  - 阶段名固定 8 个：`scope, embed, recall, rerank, context, prompt, generate, verify`。候选贯穿 ③④⑤ 用同一稳定 `key`（块主键；无主键则 `report_id#page#块序`）。

- [ ] **Step 1: 失败测试**：`to_dict` 结构与空 trace；`stage` 计时 ≥ 0

```python
def test_trace_skeleton():
    t = PipelineTrace()
    with t.stage("recall"):
        pass
    d = t.to_dict()
    assert d["version"] == 1 and "recall" in d["stages"]
    assert d["stages"]["recall"]["ms"] >= 0
```

- [ ] **Step 2: 运行确认失败**：`python -m pytest tests/test_pipeline_trace.py -v`
- [ ] **Step 3: 实现 PipelineTrace**（`src/rag/pipeline_trace.py`）
- [ ] **Step 4: search.py 埋点**（沿用现有 bailian mock 的测试方式，offline/BM25 降级路径也埋点）：
  - `scope`：识别的公司×年度组合与判定依据；解析失败时记录失败原因
  - `embed`：模型名、`cached`、ms
  - `recall`：`candidates`（≤20 条：key/报告/页/小节/scores/text 截断 200 字）、`total`、ms
  - `rerank`：`enabled`；开启时模型名、`cached`、每候选 `rerank_score` + `rank_fusion` + `rank_rerank`（↑↓ 由前端按 rank 差计算）；关闭时仅 `{"enabled": false}`
  - `context`：最终送入块（含全文）、`dropped`（family 索引 6144 token 预算截断丢块，reason="budget"）、`tokens_estimate`
  - `prompt`：完整 prompt 文本
  - `generate`：模型名、`cached`、原始 JSON 文本、解析后 facts、`usage`（缓存命中时为 null）
  - `verify`：每条 fact 的 `quote_ok` / `page_ok` / `shown`
- [ ] **Step 5: 失败测试（阶段内容）**

```python
def test_pipeline_rerank_disabled(): ...   # trace["stages"]["rerank"] == {"enabled": False}
def test_pipeline_context_budget_drops(): ...  # 用 family 型父块合成数据，超出预算的块出现在 dropped
def test_trace_none_untouched(): ...       # trace=None 时函数返回值与不传完全一致
```

- [ ] **Step 6: 运行全部通过**；既有测试不回归
- [ ] **Step 7: Commit**：`git commit -m "feat: search 全链路 pipeline 埋点与收集器"`

### Task 3: /ask debug 参数与响应组装

**Files:**
- Modify: `src/rag/api.py`（Question 模型 47-51、/ask 118-152、上游故障 503 路径）
- Test: `tests/test_api_pipeline.py`（新建）

**Interfaces:**
- Consumes: Task 2 的 `PipelineTrace.to_dict()`。
- Produces: `Question` 增 `debug: bool = False`；成功/EMPTY 响应体 `{facts, message, pipeline?}`；上游故障改为 `JSONResponse(status_code=503, content={message, pipeline（已完成阶段的部分过程）})`；422 组合超限保持现状（无 pipeline）。

- [ ] **Step 1: 失败测试**

```python
def test_ask_without_debug_omits_pipeline(): ...   # 响应无 "pipeline" 键，facts/message 与现状一致
def test_ask_with_debug_has_stages(): ...          # pipeline["stages"] 含 8 个阶段名，version==1
def test_ask_empty_recall_carries_pipeline(): ...  # 200 + facts=[] + pipeline.scope/recall 真实
def test_ask_too_many_combos_no_pipeline(): ...    # 422 且响应无 pipeline
def test_ask_upstream_failure_503_partial(): ...   # 503 带 message 与部分 pipeline
```

- [ ] **Step 2: 运行确认失败**：`python -m pytest tests/test_api_pipeline.py -v`
- [ ] **Step 3: 实现**（沿用现有 API 测试的 client/依赖注入方式）
- [ ] **Step 4: 运行通过**；全量 `python -m pytest tests/ -v` 无回归（含既有 35 例）
- [ ] **Step 5: Commit**：`git commit -m "feat: /ask debug 参数与全链路 pipeline 响应"`

### Task 4: 前端 PipelinePanel

**Files:**
- Modify: `web/lib/client.ts`（Answer 增 `pipeline?` 类型）
- Modify: `web/app/parts.tsx`（新增 `PipelinePanel`，复用现有 PDF 预览弹窗回调 parts.tsx:22-55）
- Modify: `web/app/page.tsx`（结果区接线：0 卡片时也渲染 message + 面板；页面加面板开关，默认开、内容折叠）
- Test: `npm run typecheck`；若仓库已有 web 测试基建则补组件渲染测试（无则不加，不引入新框架）

**Interfaces:**
- Consumes: Task 3 响应结构。
- Produces: `PipelinePanel({ pipeline, onOpenPage }: { pipeline: Pipeline; onOpenPage: (reportId: number, page: number) => void })`。

- [ ] **Step 1: client.ts 类型**：`Pipeline`/各 stage 类型与 Task 2 schema 一致（version、8 个 stage、scores 三字段、rank_fusion/rank_rerank、dropped、cached）
- [ ] **Step 2: PipelinePanel 组件**：按 8 步折叠面板；候选行展示三种分数（4 位小数）；④ 三段顺序对照 + ↑↓（按 rank_fusion vs rank_rerank）；⑤ 块全文原地展开 + 「看原页」按钮（调 onOpenPage）；缓存命中的阶段加「缓存」徽标；`generate.usage` 为 null 时如实显示「缓存命中，无本次用量」
- [ ] **Step 3: page.tsx 接线**：ask 时带 `debug: true`（面板开关开启时）；EMPTY/证据不足也渲染面板
- [ ] **Step 4: `npm run typecheck` 通过**
- [ ] **Step 5: Commit**：`git commit -m "feat(web): 问答全过程面板"`

### Task 5: 回归、文档与收尾

- [ ] 全量 `python -m pytest tests/ -v` 全绿 + `npm run typecheck` 通过
- [ ] README：`/ask` 参数表加 `debug` 一行；web 功能段加一句「查看全过程」面板说明
- [ ] Commit：`git commit -m "docs: README 补充 debug 参数与全过程面板"`
- [ ] 报告：分支名、提交列表、测试清单（数量与结果）、未验证项（未做真实百炼调用的端到端目检）、主栈隔离确认（未重建/重启容器）

## Self-Review 记录

- spec 8 步全映射到 Task 2/3；前端与类型映射到 Task 4；EMPTY/503/422 与 Review Focus 各有归属测试。
- 阶段名 8 个在 Task 2 定义并在 Task 3/4 引用，名称一致。
- 计划不含函数体转写；测试以名称+核心断言表达，mock 方式引用仓库现有测试。
