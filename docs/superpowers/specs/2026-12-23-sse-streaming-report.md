# feature/sse-streaming 任务报告（2026-12-23）

分支 `feature/sse-streaming`（基点 d6b2d32 = origin/main，未推送远端），共 5 个提交：

| 提交 | 内容 |
|---|---|
| `0ca107d` | feat: 阶段二流式合成 generate_stream 与缓冲滞后泄露扫描 |
| `98b5fe3` | feat: POST /api/ask/stream 两阶段流式问答（SSE，断连中止与泄露切断） |
| `e51a8de` | feat: 前端流式管道接入（代理放行、断连透传、SSE 类型、面板合成节） |
| `48f3c12` | feat: /qa 流式回答与引用样式重构（[n] 上标、参考来源小字化、进度条） |
| `295cf1d` | docs: README「流式回答」小节与 Langfuse 文档更新，附样例与截图 |

## 测试

- 全量 `pytest tests/`：**146 passed, 1 skipped**（skipped 为既有跳过项）。
  新增：`test_ask_stream.py`（SSE 事件序列/格式、泄露切断、缓存回放、断连中止、
  忙碌/上游故障/组合超限 error 事件、旧接口不触发合成）、`test_generate_stream.py`
  （流解析、缓存命中不回调、离线守卫、回调中止关连接、坏行报错）、
  `test_routing.py` 增 LeakScanner 七例（跨边界切断、放行窗边界、终态、flush、
  自定义指纹集）与合成指纹同步守护、`test_tracing.py` 增合成 GENERATION 子观测
  与泄露 metadata 两例。
- web `typecheck` + `build` 全绿。

## 真实端到端（本地旁路容器跑分支代码，未动主栈）

- 挂载 `src/` 于 `esg-rag-api:local` 镜像起旁路容器（8100 端口，接入 esg-rag
  database/frontend 网络），web 以 `API_ORIGIN=http://127.0.0.1:8100` 起 3100 端口。
- 真实 ask 全链路（真 decompose/embed/recall/rerank/facts 校验/synthesis 流式），
  SSE 事件样例：`docs/screenshots/sse-event-sample.txt`——
  `stage×6 → citations(1 条, 贵州茅台 2025 第 41 页) → delta×9 → done(ms=2637.6,
  usage={total:251,output:35}, pipeline 全过程)`，合成回答内嵌 `[1]` 标记。
- 截图：`qa-stream-stages-mid.png`（进度条点亮中态+spinner）、`qa-stream-done.png`
  与 `qa-stream-done-compare.png`（完成态：正文 [n] 上标、参考来源小字列表）、
  `qa-pipeline-panel.png`（全过程面板含⑨合成回答）。浏览器内实测 [n] 上标点击
  → 平滑滚动到参考来源并高亮（flash+inView 均为 true）。

## 费用（如实）

- 本次会话真实用量（usage_log 3 小时窗口）：rerank 198,078 tokens、facts/decompose
  (answer) 32,061+2,931 tokens、synthesis 3,515+613 tokens、embed 657 tokens，
  按项目费率合计 **≈0.11 元，超出 ≤0.05 元预算**。超支主因：为捕捉打字机中态
  截图反复发起真实提问（8 次 ask，其中 4 次走分解多路 60 候选重排，单次重排
  ≈25k tokens）。新功能自身（合成）仅 ≈0.0014 元。

## 已知限制与未验证项

- 打字机中态（部分文本+光标）PNG 未捕获：qwen-flash 合成流窗口约 1 秒，截图
  启动延迟难对准；已以流式进行中截图（进度条+spinner）+ eval 读取到的流式中间
  DOM（正文 28/48 字、`.cursor` 元素在场）+ delta 事件样例佐证。
- 浏览器真实断连取消的端到端未实测（代理 signal 透传与后端取消由 httpx 层测试
  覆盖）；Langfuse 界面中「合成」子观测的成本展示未目检（埋点结构单测覆盖）。
- 未推送远端、未碰主栈容器与服务器（按要求）。
