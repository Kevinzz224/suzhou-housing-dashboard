#!/usr/bin/env python3
"""苏州楼市 MCP 服务：默认查询工业园区「天熠东方」的房屋销售情况。

官方 Python MCP SDK 2.x 里，原来的 FastMCP 改名为 MCPServer
（from mcp.server.mcpserver import MCPServer）。本文件用的就是这一套。

传输：
    stdio（默认，本机客户端）
    streamable HTTP（--transport http，远程 MCP 连接器用 URL 接）

可选鉴权：设置环境变量 MCP_AUTH_TOKEN 后，HTTP 的 /mcp 要求
    Authorization: Bearer <token>
stdio 不检查这个令牌（令牌只保护远程端口）。/health 始终公开，方便托管平台探活。

用法：
    python scripts/mcp_server.py
    python scripts/mcp_server.py --transport http --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import housing_query  # noqa: E402
from mcp.server.auth.provider import AccessToken  # noqa: E402
from mcp.server.auth.settings import AuthSettings  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse, Response  # noqa: E402

INSTRUCTIONS = (
    "查询苏州住建局商品房可售数据（本仓库已抓取的 SQLite）。"
    "默认楼盘是苏州工业园区天熠东方（备案名天熠星湖雅苑，推广名象屿天熠东方）。"
    "project 参数留空即查这个盘，也可以填其他已入库楼盘的备案名或推广名。"
    "已售表示该房源从住建局可售列表消失，不是网签数，也没有认购数。"
    "套数只覆盖爬虫入库的查询范围（当前仓库默认是工业园区住宅 140–180㎡），"
    "不要把结果说成全盘全户型。"
)


class StaticTokenVerifier:
    """比对环境变量里的共享令牌。这不是 OAuth，只是远程部署用的一把钥匙。

    不继承 TokenVerifier：那是 typing.Protocol，子类不能实例化。
    """

    def __init__(self, token: str):
        self._token = token

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or not self._token:
            return None
        try:
            ok = _constant_compare(token, self._token)
        except (TypeError, ValueError):
            return None
        if not ok:
            return None
        return AccessToken(token=token, client_id="suzhou-housing", scopes=["housing:read"])


def _constant_compare(got: str, expected: str) -> bool:
    import secrets
    if len(got) != len(expected):
        return False
    return secrets.compare_digest(got, expected)


def _auth_token(explicit: str | None) -> str:
    if explicit is None:
        explicit = os.environ.get("MCP_AUTH_TOKEN", "")
    return (explicit or "").strip()


def _run(fn, *args, **kwargs):
    try:
        conn = housing_query.connect()
    except housing_query.QueryError as e:
        raise ToolError(str(e)) from e
    try:
        return fn(conn, *args, **kwargs)
    except housing_query.QueryError as e:
        raise ToolError(str(e)) from e
    finally:
        conn.close()


def build_server(auth_token: str | None = None) -> MCPServer:
    """构造 MCP 服务。auth_token 为 None 时读 MCP_AUTH_TOKEN；空字符串表示不鉴权。"""
    token = _auth_token(auth_token)
    kwargs = {}
    if token:
        # issuer_url 是 SDK 的必填项。这里并不发放 OAuth 令牌，客户端直接带静态 Bearer。
        kwargs["auth"] = AuthSettings(
            issuer_url="http://local.invalid/suzhou-housing-mcp",
            resource_server_url=None,
            validate_token_resource=False,
        )
        kwargs["token_verifier"] = StaticTokenVerifier(token)

    server = MCPServer(
        "suzhou-housing",
        title="苏州楼市 · 天熠东方",
        instructions=INSTRUCTIONS,
        **kwargs,
    )

    @server.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health(_request: Request) -> Response:
        """托管平台探活。不要求令牌，也不返回令牌。"""
        db_path = housing_query.resolve_db_path()
        body: dict = {
            "ok": False,
            "db": db_path,
            "auth_required": bool(token),
            "mcp_path": "/mcp",
        }
        try:
            conn = housing_query.connect(db_path)
        except housing_query.QueryError as e:
            body["error"] = str(e)
            return JSONResponse(body, status_code=503)
        try:
            scope = housing_query.scope_note(conn)
            body["ok"] = True
            body["last_crawl"] = scope.get("last_crawl")
            body["default_project"] = housing_query.default_project_name()
        finally:
            conn.close()
        return JSONResponse(body)

    @server.tool(
        name="list_projects",
        title="已入库楼盘",
        description=(
            "列出数据库里能查询的全部楼盘（备案名、推广名、在售/已售套数、参考均价）。"
            "默认楼盘会标 is_default。想查天熠东方以外的盘时，先用它确认名称。"
        ),
        structured_output=False,
    )
    def list_projects() -> dict:
        return _run(housing_query.list_projects)

    @server.tool(
        name="project_sales_summary",
        title="楼盘销售概况",
        description=(
            "当前房屋销售概况。默认是苏州工业园区天熠东方"
            "（备案名天熠星湖雅苑，推广名象屿天熠东方）。"
            "返回在售、已售/下架、参考单价、总价推算、近 7/30 天去化、分楼栋套数。"
            "project 留空用默认盘；也可传其他楼盘的备案名或推广名。"
            "没有网签、认购字段。"
        ),
        structured_output=False,
    )
    def project_sales_summary(project: str = "") -> dict:
        """project: 楼盘名。留空则查询天熠东方。"""
        return _run(housing_query.sales_summary, project)

    @server.tool(
        name="project_building_breakdown",
        title="分楼栋分户明细",
        description=(
            "按楼栋列出可售/已售套数、参考单价，以及每一套的房号、面积、单价、状态。"
            "默认楼盘是天熠东方。include_units 为 false 时只返回楼栋合计，不展开每一套。"
        ),
        structured_output=False,
    )
    def project_building_breakdown(project: str = "", include_units: bool = True) -> dict:
        """project 留空则查询天熠东方。include_units 为 false 时省略分户清单。"""
        return _run(housing_query.building_breakdown, project, include_units)

    @server.tool(
        name="project_sales_history",
        title="销售变化与快照对比",
        description=(
            "某个日期区间内的可售存量（按天，取当天最后一次抓取），"
            "以及「上一自然日最后一次抓取」和「区间内最后一次抓取」的可售套数差、"
            "两次之间卖掉和新挂的房源。同一轮抓取会连写多条快照，不会拿它们互相比。"
            "同时给出整个区间内记为已售、以及首次出现的房源。"
            "日期格式 YYYY-MM-DD。两个都留空则从今天往前 30 天。默认楼盘是天熠东方。"
        ),
        structured_output=False,
    )
    def project_sales_history(project: str = "", date_from: str = "", date_to: str = "") -> dict:
        """date_from / date_to 为 YYYY-MM-DD，留空则最近 30 天。project 留空则查询天熠东方。"""
        return _run(housing_query.sales_history, project, date_from, date_to)

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="苏州楼市 MCP（默认查询天熠东方）")
    parser.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default=os.environ.get("MCP_TRANSPORT", "stdio"),
        help="stdio 供本机客户端；http 是 streamable HTTP，路径 /mcp",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MCP_HOST", "127.0.0.1"),
        help="HTTP 监听地址。对外发布用 0.0.0.0",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT") or os.environ.get("MCP_PORT") or "8000"),
        help="HTTP 端口。托管平台注入的 PORT 优先于 MCP_PORT",
    )
    parser.add_argument("--path", default="/mcp", help="streamable HTTP 路径")
    args = parser.parse_args(argv)

    server = build_server()
    if args.transport == "stdio":
        server.run(transport="stdio")
        return

    # 绑在 127.0.0.1 时 SDK 会打开 DNS 重绑定防护；0.0.0.0 保持关闭，
    # 否则反向代理改写后的 Host 会被拒绝。远程端口请设置 MCP_AUTH_TOKEN。
    print(
        f"streamable HTTP MCP: http://{args.host}:{args.port}{args.path}  "
        f"(auth={'on' if _auth_token(None) else 'off'})",
        file=sys.stderr,
    )
    server.run(
        transport="streamable-http",
        host=args.host,
        port=args.port,
        streamable_http_path=args.path,
        json_response=True,
        stateless_http=True,
    )


if __name__ == "__main__":
    main()
