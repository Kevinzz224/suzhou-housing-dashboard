# 远程 MCP（streamable HTTP）。镜像里带上已抓取的 data/housing.db。
# 住建局数据由仓库的每日爬虫提交；打开「随 main 自动部署」后，新快照会在下次构建进镜像。
FROM python:3.12-slim

WORKDIR /app

COPY requirements-mcp.txt .
RUN pip install --no-cache-dir -r requirements-mcp.txt

COPY scripts/mcp_server.py scripts/housing_query.py scripts/serve.py scripts/mcp_config.json scripts/queries.json scripts/
COPY scripts/sites/suzhou.json scripts/sites/suzhou.json
COPY data/housing.db data/housing.db

ENV HOUSING_DB=/app/data/housing.db \
    MCP_TRANSPORT=http \
    MCP_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1

EXPOSE 8000

# 平台注入的 PORT 由 mcp_server.py 读取（Render / Railway / Fly 都是这样）。
CMD ["python", "scripts/mcp_server.py", "--transport", "http", "--host", "0.0.0.0"]
