# btc-scan

每 30 分钟抓取 OKX 行情与四方向新闻，生成 400 字消息面报告，推送到 Bark。

- 代码在 `cloud/`
- 定时任务在 `.github/workflows/btc-scan.yml`
- 需要仓库 Secret：`BARK_URL`

## AI 算力三巨头（NVDA / AVGO / MU）

- `.github/workflows/aichip-news.yml`：每 2 小时抓 Google News RSS（中英）
  + Nasdaq 实时价，去重后推送；无新增也会推一条极简「无新增」。
- `.github/workflows/aichip-events.yml`：每天 08:30（北京时间）推
  未来 7 天事件日历（Nasdaq 财报/除息 + Forex Factory 美国高影响宏观）
  与重点预警（财报、宏观的仓位自查与情景思路）。
- 代码：`cloud/aichip_common.py`、`cloud/aichip_news.py`、
  `cloud/aichip_events.py`；新闻去重状态用 Actions cache 保存。
