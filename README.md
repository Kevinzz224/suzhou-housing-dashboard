# 苏州楼市在售看板 🏙️

自动抓取苏州市区商品房销售网上管理系统（住建局）的**可售房源**数据，
每日 **09:00（北京时间）** 更新，纯静态页面，**零服务器、零费用、不依赖 AI**。

每日运行不再使用 GitHub Actions 自带的 `schedule`：原先排在北京 09:07，
实际经常晚 6～9 小时，拖到 15:00–19:00 才开跑。改由外部调度在 09:00 调用
`workflow_dispatch`（`POST /repos/Kevinzz224/suzhou-housing-dashboard/actions/workflows/daily-crawl.yml/dispatches`，
`ref=main`，不传 inputs）。不传 `force` 时与从前的定时任务一样走「今天已抓取」守卫；
页面上的手动重抓才会带 `force=true`。

## 📱 手机看板

部署后访问：`https://<你的用户名>.github.io/<仓库名>/`

功能：
- **项目列表**：在售套数 / 均价 / 面积 / 去化率，可按"在售最多/去化最快/均价最高/成交最多"排序
- **项目详情**：近 7 天 / 30 天成交套数与金额、去化速度（套/天）、预计清盘天数、存量趋势曲线、在售房源清单、最近成交记录
- **订阅**：收藏关注楼盘（静态托管下订阅写入 `web/subscriptions.json`）

## 🔧 本地运行

```bash
# 1. 抓一次数据
python scripts/webforms_crawl.py --site scripts/sites/suzhou.json --db data/housing.db \
  --param ddl_qy=RD002 --param txt_Area1=140 --param txt_Area2=180 \
  --param ddl_houseclass=1 --param rb_HF_CODE=-1

# 2A. 本地看板（带 API，订阅可写）
python scripts/serve.py --db data/housing.db --port 8899
#     打开 http://127.0.0.1:8899

# 2B. 或导出静态 JSON（部署用）
python scripts/export_static.py --db data/housing.db --out web/data.json
```

## 🎯 查询参数（苏州站）

| 参数 | 说明 |
|---|---|
| `ddl_qy` | `RD002`工业园区 / `RD003`吴中 / `RD004`相城 / `RD005`高新 / `RD001`姑苏 / `RD008`吴江 |
| `ddl_houseclass` | `1`住宅 / `2`非住宅 |
| `txt_Area1` / `txt_Area2` | 建筑面积区间（㎡）|
| `txt_Price1` / `txt_Price2` | 总价区间（元）|

> 默认已配置为 **工业园区 · 住宅 · 140~180㎡**，改工作流里的 `--param` 即可换条件。

## 📊 数据口径

- 站点只展示**未售**房源。某套房源从列表消失 = 已成交/下架，本工具据此记为"已售"，
  这是"去化速度"的数据来源。
- 每次抓取写一条快照（在售数、新增数、售出数），趋势曲线即存量变化。
- 有失败页时跳过"消失判定"，避免把"没爬到"误判为"已售"。

## 🔌 MCP：查询工业园区楼盘销售

给 AI 助手用的只读接口。**只查工业园区**，而且**只读本地库** `data/housing.db`。
每日爬虫已经把住建局数据抓进来了，工具调用不会再打开住建局网站。

没有默认楼盘。`project` 必填，可以是备案名、推广名或别名（例如「天熠东方」→ 天熠星湖雅苑，「绿城凤起潮鸣」→ 凤起潮鸣苑，「保利珺华赋」→ 君华雅筑）。对上多个盘时返回候选，不猜测。园区以外的区域会直接拒绝。

官方 Python SDK 2.x 里 FastMCP 已改名为 `MCPServer`。依赖只在跑 MCP 时需要，每日爬虫仍是标准库。

```bash
pip install -r requirements-mcp.txt
python scripts/mcp_server.py                         # stdio
python scripts/mcp_server.py --transport http --host 127.0.0.1 --port 8000
python scripts/mcp_demo.py                           # 用本地库查三个园区楼盘
```

| 工具 | 作用 |
|---|---|
| `search_projects` | 按名字在本地库里搜工业园区楼盘，模糊时返回备案名、推广名、地址、开发商 |
| `list_projects` | 列出已入库的园区楼盘 |
| `project_sales_summary` | 在售 / 已售、参考单价、近 7/30 天去化、分楼栋套数、`coverage` |
| `project_building_breakdown` | 分楼栋、分户。`include_units=false` 只要合计 |
| `project_sales_history` | 日期区间内的可售变化，以及上一天和最近一次抓取的对比 |

`coverage` 会写明筛选。当前每日任务主要是工业园区住宅 **140–180㎡**（另有珺华赋 180㎡ 以上），所以 `complete` 为 false，**不是全户型**。没有网签、认购字段。已售 = 从可售列表消失。

2026-11-28 那次每日抓取（本地库，查询时未访问住建局）：

| 问法 | 备案名 | 在售 | 已售 | 跟踪套数 | 参考均价 |
|---|---|---:|---:|---:|---:|
| 天熠东方 | 天熠星湖雅苑 | 39 | 7 | 46 | 50896 元/㎡ |
| 绿城凤起潮鸣 | 凤起潮鸣苑 | 68 | 11 | 79 | 57341 元/㎡ |
| 保利珺华赋 | 君华雅筑 | 25 | 31 | 56 | 42127 元/㎡ |

天熠东方地址是苏州工业园区八达街108号，开发商苏州象昊房地产开发有限公司。2/9/15 幢在这批数据里没有已售，3 幢 18 套可售、7 套已售。11-27 到 11-28 可售都是 39，没有新增消失。

本机接入：

```json
{
  "mcpServers": {
    "suzhou-housing": {
      "command": "python3",
      "args": ["scripts/mcp_server.py"],
      "cwd": "/你的路径/本仓库"
    }
  }
}
```

远程地址是 `https://<主机>/mcp`。设了 `MCP_AUTH_TOKEN` 后要带 `Authorization: Bearer <令牌>`。`/health` 不鉴权。

公网部署用仓库里的 `Dockerfile`（例如 Render 免费 Web Service，健康检查 `/health`）。进程只读镜像里的 `data/housing.db`，不需要能访问住建局。每日爬虫把新库提交到 `main` 之后要重新构建镜像，否则线上还是构建时那一版。挂到公网前一定要设 `MCP_AUTH_TOKEN`。

## ⚠️ 已知坑

1. **苏州站没有屏蔽海外 IP**（实测 GitHub Actions 的 IP 可正常抓取；
   注意隔壁厦门站是屏蔽的，不可照搬）。
2. WebForms 翻页必须用**上一页返回的 VIEWSTATE**，用首次 GET 的会静默失败。
3. 查询控件名必须带 `ctl00$MainContent$` 前缀，漏了会静默返回全量数据。
4. 传空串参数会让筛选失效，空值必须省略。

## 免责声明

数据来自政府部门公开页面，仅供个人研究参考，不构成投资建议。
