#!/usr/bin/env python3
"""MCP 工具：进程内会话、stdio 子进程、带令牌的 streamable HTTP。"""
import json
import os
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

try:
    import mcp
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters
except ImportError:  # pragma: no cover
    mcp = None


def _text(result) -> str:
    parts = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@unittest.skipUnless(mcp is not None, "未安装 mcp，跳过。pip install -r requirements-mcp.txt")
class McpServerTest(unittest.IsolatedAsyncioTestCase):
    async def test_inprocess_tools_return_tianyi(self):
        import mcp_server

        server = mcp_server.build_server(auth_token="")
        async with Client(server) as client:
            listed = await client.list_tools()
            names = sorted(tool.name for tool in listed.tools)
            self.assertEqual(
                names,
                [
                    "list_projects",
                    "project_building_breakdown",
                    "project_sales_history",
                    "project_sales_summary",
                    "search_projects",
                ],
            )
            missing = json.loads(_text(await client.call_tool("project_sales_summary", {"project": ""})))
            self.assertTrue(missing.get("need_project"))

            summary = json.loads(_text(await client.call_tool(
                "project_sales_summary", {"project": "天熠东方"}
            )))
            self.assertEqual(summary["project"], "天熠星湖雅苑")
            self.assertEqual(summary["district"], "工业园区")
            self.assertGreater(summary["available"], 0)
            self.assertFalse(summary["coverage"]["complete"])

            ambiguous = json.loads(_text(await client.call_tool(
                "search_projects", {"query": "雅"}
            )))
            self.assertGreater(ambiguous["candidate_count"], 1)
            self.assertIn("district", ambiguous["candidates"][0])
            self.assertIn("company", ambiguous["candidates"][0])

            buildings = json.loads(_text(await client.call_tool(
                "project_building_breakdown", {"project": "天熠东方"}
            )))
            self.assertEqual(buildings["units_tracked"], summary["units_tracked"])

            history = json.loads(_text(await client.call_tool(
                "project_sales_history", {"project": "象屿天熠东方"}
            )))
            self.assertEqual(history["project"], "天熠星湖雅苑")
            self.assertIsNotNone(history["latest_vs_previous"])

    async def test_stdio_subprocess(self):
        server = StdioServerParameters(
            command=sys.executable,
            args=[os.path.join(SCRIPTS, "mcp_server.py")],
            cwd=ROOT,
            env={"HOUSING_DB": os.path.join(ROOT, "data", "housing.db")},
        )
        async with Client(server) as client:
            result = await client.call_tool(
                "project_sales_summary", {"project": "天熠东方"}
            )
            self.assertFalse(result.is_error)
            summary = json.loads(_text(result))
            self.assertEqual(summary["project"], "天熠星湖雅苑")
            self.assertGreater(summary["units_tracked"], 0)

    async def test_streamable_http_auth(self):
        import mcp_server
        import uvicorn
        from mcp.client.session import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        try:
            import httpx2
        except ImportError:
            import httpx as httpx2  # type: ignore

        token = "test-token-please-rotate"
        server = mcp_server.build_server(auth_token=token)
        port = _free_port()
        app = server.streamable_http_app(
            stateless_http=True,
            json_response=True,
            host="127.0.0.1",
        )
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        httpd = uvicorn.Server(config)
        thread = threading.Thread(target=httpd.run, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            self._wait_health(base)
            health = json.loads(urllib.request.urlopen(base + "/health", timeout=5).read().decode())
            self.assertTrue(health["ok"])
            self.assertTrue(health["auth_required"])
            self.assertTrue(health["project_required"])

            req = urllib.request.Request(
                base + "/mcp",
                data=b"{}",
                method="POST",
                headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(caught.exception.code, 401)

            async with httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            ) as http:
                async with streamable_http_client(base + "/mcp", http_client=http) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(
                            "project_sales_summary",
                            {"project": "君华雅筑", "district": "工业园区"},
                        )
            self.assertFalse(result.is_error)
            summary = json.loads(_text(result))
            self.assertEqual(summary["project"], "君华雅筑")
            self.assertEqual(summary["district"], "工业园区")
            self.assertGreater(summary["units_tracked"], 0)
        finally:
            httpd.should_exit = True
            thread.join(timeout=5)

    def _wait_health(self, base: str) -> None:
        import time
        last = None
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/health", timeout=1)
                return
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(0.1)
        self.fail(f"HTTP 服务没有起来: {last}")


if __name__ == "__main__":
    unittest.main()
