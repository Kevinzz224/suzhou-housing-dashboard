#!/usr/bin/env python3
"""对真实 housing.db 调用四个 MCP 工具，并把结果打到标准输出。

    python scripts/mcp_demo.py

退出码 0 表示天熠东方（天熠星湖雅苑）的概况、分栋和快照对比都返回了数据。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from mcp import Client  # noqa: E402

import mcp_server  # noqa: E402


def _text(result) -> str:
    parts = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    if result.is_error:
        raise SystemExit("工具返回错误:\n" + "\n".join(parts))
    return "\n".join(parts)


async def main() -> None:
    server = mcp_server.build_server(auth_token="")
    calls = [
        ("project_sales_summary", {}),
        ("project_building_breakdown", {"include_units": True}),
        ("project_sales_history", {}),
        ("list_projects", {}),
    ]
    async with Client(server) as client:
        listed = await client.list_tools()
        names = [tool.name for tool in listed.tools]
        print("工具:", ", ".join(names))
        print("=" * 60)
        payloads = {}
        for name, args in calls:
            raw = _text(await client.call_tool(name, args))
            payload = json.loads(raw)
            payloads[name] = payload
            print(f"\n## {name} {args or ''}")
            if name == "project_building_breakdown":
                shown = json.loads(raw)
                for building in shown["buildings"]:
                    units = building.get("units") or []
                    building["units_preview"] = units[:2]
                    building["units_omitted"] = max(0, len(units) - 2)
                    del building["units"]
                print(json.dumps(shown, ensure_ascii=False, indent=2))
            elif name == "list_projects":
                print(json.dumps({
                    "count": payload["count"],
                    "default_project": payload["default_project"],
                    "default_display": payload["default_display"],
                    "projects": [
                        {
                            "display": p["display"],
                            "project": p["project"],
                            "available": p["available"],
                            "sold": p["sold"],
                            "is_default": p["is_default"],
                        }
                        for p in payload["projects"]
                        if p["is_default"] or "天熠" in (p["project"] + p["display"])
                    ],
                }, ensure_ascii=False, indent=2))
            else:
                shown = dict(payload)
                shown.pop("scope", None)
                if name == "project_sales_history":
                    shown["daily"] = shown["daily"][-5:]
                    shown["daily_note"] = "仅打印最后 5 天，完整序列在工具返回值里"
                print(json.dumps(shown, ensure_ascii=False, indent=2))

    summary = payloads["project_sales_summary"]
    history = payloads["project_sales_history"]
    buildings = payloads["project_building_breakdown"]
    if summary["project"] != "天熠星湖雅苑":
        raise SystemExit(f"默认楼盘不是天熠星湖雅苑: {summary['project']}")
    if summary["available"] <= 0 or summary["units_tracked"] <= 0:
        raise SystemExit("天熠东方没有房源数据")
    if buildings["units_tracked"] != summary["units_tracked"]:
        raise SystemExit("分栋套数与概况不一致")
    if not history.get("latest_vs_previous"):
        raise SystemExit("没有最近两次快照对比")
    print("\n[ok] 天熠东方 在售", summary["available"], "已售", summary["sold"],
          "跟踪", summary["units_tracked"])


if __name__ == "__main__":
    asyncio.run(main())
