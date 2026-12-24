# 年报解析管线与管理后台

## 常驻解析管线（esg-annual-ingest）

服务器上的 systemd 服务连续处理年报解析，**不再每日休眠**：

```bash
systemctl status esg-annual-ingest        # 服务状态（enabled + Restart=on-failure 自愈）
journalctl -u esg-annual-ingest -f        # 实时日志
```

每轮（间隔 5 分钟）按顺序执行：

1. **报告行注册**：registry（含手动上传）写入 annual.reports；
2. **收集**：轮询 MinerU 云端已完成的部分，下载发布（窗口约 4 分钟，未完成的下一轮继续）；
3. **OCR**：页级图片/表格区域识别（缓存命中则零调用）；
4. **入库**：切块 + 向量嵌入 + lexicon 重建（事务保证无半成品）；
5. **提交**：将尚未解析的部分全量提交 MinerU——**本地不做 pacing**，超出配额的部分由
   MinerU 服务端自动降优先级排队，完成即被下一轮收集；
6. **进度快照**：原子写入 `data/raw/annual/ingest-status.json`（心跳/报告状态/队列计数）。

MinerU 失败的部分会在批次记录上标 `failed` 并计入队列汇总；进程重启后从
批次记录与 archives 解析包断点续跑，已入库报告按报告粒度幂等跳过。

## 管理后台：解析进度面板

`管理后台 → 解析进度` tab（30 秒自动刷新）：

- 队列汇总卡：已提交部分 / 解析中 / 解析完成 / 失败 / 降优先级排队；
- 每份报告一行：状态徽标（待提交 → 解析中 → 解析完成待入库 → 已入库）+ 进度条
  （已入库页 / 估算页）+ 切片数；
- 心跳 15 分钟内视为「管线运行中」，丢失则提示心跳丢失。

### 端点示例

```bash
curl -H "Cookie: esg_session=<管理员会话>" https://<host>/api/admin/ingest-status
```

```json
{
  "reports": [{"rid": "1223374217", "code": "600233", "year": 2024, "title": "…",
               "status": "已入库", "pages_est": 301, "pages_done": 301,
               "chunks": 621, "progress": 1.0}],
  "queue": {"submitted": 58, "parsing": 0, "done": 58, "failed": 0, "deferred": 0},
  "service": {"updated_at": "2026-12-24T16:00:00+08:00", "running": true}
}
```

## 管理后台：切片查看

`报告管理 → 每行「切片」`：汇总卡（切片总数 / 字符总量 / 平均 / 最大最小 / 覆盖页数）
+ 切片表（页码 / 章节 / 字符数 / 前 120 字预览），行点击展开全文。
解析中的报告标题注明「解析进行中，以下为已完成部分」。

```bash
curl -H "Cookie: esg_session=…" https://<host>/api/admin/reports/1223374217/chunks
curl -H "Cookie: esg_session=…" https://<host>/api/admin/reports/1223374217/chunks/1223374217000000
```

## 管理后台：文档管理（上传 / 删除 / 编辑）

- **上传年报**：`报告管理 → 上传年报`，PDF（≤100MB，头字节校验）+ 公司代码 / 名称 /
  年度 / 标题表单。存 `data/raw/annual/manual/`、写 annual.reports 与 registry
  （source=manual、状态=待解析），常驻管线下一轮自动解析。上传即时返回，
  前端跳转解析进度。
- **删除**：报告行「删除」→ 输入公司名二次确认 → 级联清理
  annual.reports / pages / chunks / artifacts / citations 与 metrics，PDF 移入
  `data/raw/trash/`（30 天后再物理清理），registry 标 deleted，进度面板消失。
  解析中的报告禁删（409，按钮流程提示）。
- **编辑**：报告行「编辑」改标题与公司名（v1：代码与年度建后锁死）。

```bash
curl -H "Cookie: esg_session=…" -F "file=@report.pdf" -F "code=600233" \
  -F "name=圆通速递" -F "year=2024" -F "title=圆通 2024 年报" \
  https://<host>/api/admin/reports
```
