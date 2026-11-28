# 苏州楼市在售看板 🏙️

自动抓取苏州市区商品房销售网上管理系统（住建局）的**可售房源**数据，
每日 9:00（北京时间）自动更新，纯静态页面，**零服务器、零费用、不依赖 AI**。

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

## 🔌 MCP：查询天熠东方销售情况

给 AI 助手用的只读接口。默认楼盘是工业园区 **天熠东方**（备案名「天熠星湖雅苑」，推广名「象屿天熠东方」）。数据仍是爬虫写进 `data/housing.db` 的那一份，计算复用 `scripts/serve.py`，不另写一套抓取。

官方 Python SDK 2.x 里 FastMCP 已改名为 `MCPServer`（`mcp.server.mcpserver`）。依赖只在跑 MCP 时需要，每日爬虫和静态看板继续零依赖。

```bash
pip install -r requirements-mcp.txt

# 本机 stdio（Cursor / Claude Desktop 用命令启动）
python scripts/mcp_server.py

# 远程 streamable HTTP，端点 /mcp
python scripts/mcp_server.py --transport http --host 127.0.0.1 --port 8000

# 对着真实库把四个工具跑一遍，并打印天熠东方的结果
python scripts/mcp_demo.py
```

环境变量：

| 变量 | 作用 |
|---|---|
| `HOUSING_DB` | SQLite 路径，默认 `data/housing.db` |
| `DEFAULT_PROJECT` | 省略 `project` 时查哪个盘，默认读 `scripts/mcp_config.json` 的「天熠东方」 |
| `MCP_AUTH_TOKEN` | 设了之后，HTTP `/mcp` 必须带 `Authorization: Bearer <令牌>`。stdio 不检查。`/health` 始终公开 |
| `MCP_HOST` / `PORT` | HTTP 监听地址和端口。托管平台注入的 `PORT` 优先 |

换默认盘或加别名：改 `scripts/mcp_config.json` 的 `default_project` / `aliases`。库里已有的其他楼盘不用改配置，工具的 `project` 参数直接传备案名或推广名即可（例如「保利珺华赋」）。

### 工具

| 工具 | 作用 |
|---|---|
| `project_sales_summary` | 当前概况：在售、已售、参考单价、推算总价、近 7/30 天去化、分楼栋套数。`project` 留空即天熠东方 |
| `project_building_breakdown` | 分楼栋、分户。`include_units=false` 时只要楼栋合计 |
| `project_sales_history` | 日期区间内按天的可售存量，以及「上一天最后一次抓取」对「区间内最后一次抓取」的套数差和期间成交。日期 `YYYY-MM-DD`，都留空则最近 30 天 |
| `list_projects` | 库里全部楼盘，标出哪个是默认 |

口径（工具返回里的 `caveat` 也会再说一遍）：

- 来源是住建局**可售房源**页。房源从列表消失，记为「已售/下架」。**没有网签、认购字段**，对应计数固定是 `null`。
- 单价是页面「参考单价」（元/㎡）。`total_price_wan` 是单价 × 面积，单位万元。
- 当前仓库只入库「工业园区住宅 140–180㎡」（另有一条珺华赋 180㎡ 以上的查询，和天熠无关）。天熠东方的数字是这一段，不是全盘全户型。2026-11-28 用项目名「天熠星湖雅苑」、不限面积去站点查，页面报 **183 套可售**；本库同一时刻只跟踪到 140–180㎡ 的 46 套（在售 39、已售 7）。要跟踪其余户型，在 `scripts/queries.json` 加一条 `txt_Pro=天熠星湖雅苑` 的查询（面积条件不要传空字符串，见下方「已知坑」），等下一次抓取入库后，这些工具会自动算进去。

下面是 2026-11-28 16:52（北京时间）那次抓取的真实返回，之后每日更新，套数会变。

`project_sales_summary`（节选）：

```json
{
  "project": "天熠星湖雅苑",
  "display": "象屿天熠东方",
  "company": "苏州象昊房地产开发有限公司",
  "address": "苏州工业园区八达街108号天熠星湖雅苑",
  "available": 39,
  "sold": 7,
  "units_tracked": 46,
  "avg_unit_price": 50896,
  "min_unit_price": 46176,
  "max_unit_price": 53099,
  "avg_area_sqm": 164.8,
  "avg_total_price_wan": 838.1,
  "sold_7d": 0,
  "sold_30d": 5,
  "sold_per_day_30d": 0.17,
  "amount_30d_wan": 4251.3,
  "buildings": [
    {"building_label": "2幢", "available": 16, "sold": 0, "total": 16},
    {"building_label": "3幢", "available": 18, "sold": 7, "total": 25},
    {"building_label": "9幢", "available": 2, "sold": 0, "total": 2},
    {"building_label": "15幢", "available": 3, "sold": 0, "total": 3}
  ],
  "wangqian_count": null,
  "rengou_count": null
}
```

`project_building_breakdown` 里一套的形状：

```json
{
  "key_id": "55251.3.401_MD001",
  "building_label": "3幢",
  "unit": "401",
  "floor": "4",
  "layout": "4室2厅2卫",
  "area_sqm": 162.39,
  "unit_price": 51849.0,
  "total_price_wan": 842.0,
  "status": "已售",
  "sold_at": "2026-11-18 16:29:41"
}
```

`project_sales_history` 的快照对比（同一轮抓取会连写多条，所以对比的是上一自然日，不是相差几秒的那两条）：

```json
{
  "previous": {"taken_at": "2026-11-27 17:38:26", "available": 39},
  "latest": {"taken_at": "2026-11-28 16:52:36", "available": 39},
  "available_delta": 0,
  "sold_between": []
}
```

区间内记为已售的有 5 套，都在 3 幢（11-02 两套、11-05 一套、11-18 两套）。

### 接到客户端

本机 stdio：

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

远程（Cursor 的 MCP 连接器填 URL）：`https://<主机>/mcp`  
请求头：`Authorization: Bearer <MCP_AUTH_TOKEN>`

### 放到公网 URL

服务本身不访问住建局，只读镜像里的 `data/housing.db`。住建局页面在 GitHub Actions 上能抓（苏州站不屏蔽这些 IP）；本环境 2026-11-28 直连查询页也是 HTTP 200。远程 MCP 不需要部署在国内。

任意能跑 Docker、给出 HTTPS 的平台都可以。仓库里的 `Dockerfile` 和 `render.yaml` 按 [Render](https://render.com) 免费 Web Service 写的，步骤：

1. 把本仓库推到 GitHub（Render 要能读到）。
2. Render → New → Blueprint，选中 `render.yaml`；或 New → Web Service，运行时选 Docker，健康检查路径填 `/health`。
3. 环境变量只需要两样：`MCP_HOST=0.0.0.0`（文件里已有），以及 `MCP_AUTH_TOKEN`（自己生成一长串随机字符串，**不要写进仓库**）。端口用平台注入的 `PORT`，程序会读。
4. 部署完成后，MCP 地址是 `https://<服务名>.onrender.com/mcp`。先打开 `https://<服务名>.onrender.com/health`，应返回 `"ok": true` 和 `last_crawl`。
5. 客户端 URL 填上面的 `/mcp`，请求头带 `Authorization: Bearer <同一把令牌>`。不带令牌会 401。
6. 免费实例闲置会休眠，第一次调用要等它醒。每日爬虫把新的 `data/housing.db` 提交到 `main` 之后，需要重新构建镜像，否则线上仍是构建时的那一版。Render 打开 auto-deploy 后，数据提交会触发重新构建。

不设 `MCP_AUTH_TOKEN` 时 `/mcp` 对公网开放。挂到公网之前一定要设。

## ⚠️ 已知坑

1. **苏州站没有屏蔽海外 IP**（实测 GitHub Actions 的 IP 可正常抓取；
   注意隔壁厦门站是屏蔽的，不可照搬）。
2. WebForms 翻页必须用**上一页返回的 VIEWSTATE**，用首次 GET 的会静默失败。
3. 查询控件名必须带 `ctl00$MainContent$` 前缀，漏了会静默返回全量数据。
4. 传空串参数会让筛选失效，空值必须省略。

## 免责声明

数据来自政府部门公开页面，仅供个人研究参考，不构成投资建议。
