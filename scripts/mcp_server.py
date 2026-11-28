#!/usr/bin/env python3
"""苏州楼市 MCP 服务：按楼盘名查询住建局可售数据。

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
    "只查询苏州工业园区、已经由每日爬虫写入本地数据库的商品房可售数据。"
    "不要为了回答去访问住建局网站。不查吴中、相城、高新、姑苏、吴江。"
    "project 必填，可以是备案名、推广名或别名。没有默认楼盘。"
    "名字对上多个楼盘时不要猜，把候选（备案名、推广名、地址、开发商）交给用户选。"
    "coverage 会说明这次数字来自哪次抓取、有没有面积筛选。数字往往不是全户型。"
    "已售表示房源从可售列表消失，不是网签，也没有认购数。"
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
        return fn(*args, **kwargs)
    except housing_query.QueryError as e:
        raise ToolError(str(e)) from e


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
        title="苏州楼市销售查询",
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
            body["project_required"] = True
            body["stale_hours"] = housing_query.stale_hours()
        finally:
            conn.close()
        return JSONResponse(body)

    @server.tool(
        name="search_projects",
        title="搜索楼盘",
        description=(
            "在本地库里按备案名、推广名或别名搜索工业园区楼盘。"
            "对得上多个时返回候选：备案名、推广名、地址、开发商。不访问住建局，也不查园区以外。"
        ),
        structured_output=False,
    )
    def search_projects(query: str, district: str = "") -> dict:
        """query 必填。只查本地库。"""
        return _run(housing_query.search_projects, query, district)

    @server.tool(
        name="list_projects",
        title="已入库楼盘",
        description=(
            "列出工业园区已入库的楼盘：备案名、推广名、地址、开发商、在售/已售，以及 coverage。"
            "不包含园区以外的区。"
        ),
        structured_output=False,
    )
    def list_projects(district: str = "") -> dict:
        """只返回工业园区。传入其他区会得到说明，而不是去查那个区。"""
        return _run(housing_query.list_projects, district)

    @server.tool(
        name="project_sales_summary",
        title="楼盘销售概况",
        description=(
            "工业园区某个楼盘当前的住宅销售概况，读本地每日抓取的库。project 必填，没有默认楼盘。"
            "返回在售、已售/下架、参考单价、近 7/30 天去化、分楼栋套数和 coverage。"
            "多个楼盘都匹配时返回候选，不猜测。没有网签、认购字段。不会现场打开住建局。"
        ),
        structured_output=False,
    )
    def project_sales_summary(project: str, district: str = "") -> dict:
        """project 必填。只查本地库。"""
        return _run(housing_query.sales_summary, project, district)

    @server.tool(
        name="project_building_breakdown",
        title="分楼栋分户明细",
        description=(
            "工业园区某个楼盘按楼栋、分户的可售/已售、面积和参考单价。读本地库。project 必填。"
            "include_units=false 时只返回楼栋合计。"
        ),
        structured_output=False,
    )
    def project_building_breakdown(
        project: str, district: str = "", include_units: bool = True,
    ) -> dict:
        """project 必填。只查本地库。"""
        return _run(housing_query.building_breakdown, project, district, include_units)

    @server.tool(
        name="project_sales_history",
        title="销售变化与快照对比",
        description=(
            "工业园区某个楼盘在日期区间内的可售存量，以及上一自然日和最近一次本地抓取的套数差。"
            "project 必填。日期 YYYY-MM-DD，留空则最近 30 天。只统计已经入库的房源，不访问住建局。"
        ),
        structured_output=False,
    )
    def project_sales_history(
        project: str, district: str = "", date_from: str = "", date_to: str = "",
    ) -> dict:
        """project 必填。date_from / date_to 为 YYYY-MM-DD。只查本地库。"""
        return _run(housing_query.sales_history, project, district, date_from, date_to)

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="苏州楼市 MCP（按项目名查询，无默认楼盘）")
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
