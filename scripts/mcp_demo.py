#!/usr/bin/env python3
"""对本地 housing.db 调用 MCP 工具。不访问住建局。

    python scripts/mcp_demo.py

只读本地每日抓取的库，不访问住建局。工业园区三个楼盘，没有默认盘：
- 天熠东方（别名）
- 绿城凤起潮鸣
- 保利珺华赋

退出码 0 表示三个楼盘都从本地库返回了套数和 coverage。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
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


def _show(payload: dict) -> dict:
    """打印用的节选，避免把每一套都倒出来。"""
    shown = dict(payload)
    shown.pop("caveat", None)
    buildings = shown.get("buildings")
    if isinstance(buildings, list):
        brief = []
        for building in buildings:
            item = {k: building[k] for k in building if k != "units"}
            units = building.get("units") or []
            if units:
                item["units_preview"] = units[:1]
                item["unit_count"] = len(units)
            brief.append(item)
        shown["buildings"] = brief
    history = shown.get("daily")
    if isinstance(history, list) and len(history) > 3:
        shown["daily"] = history[-3:]
        shown["daily_note"] = "只打印最后 3 天"
    for key in ("sold_in_range", "newly_listed_in_range", "recent_sold"):
        rows = shown.get(key)
        if isinstance(rows, list) and len(rows) > 3:
            shown[key] = rows[:3]
            shown[key + "_omitted"] = len(rows) - 3
    pair = shown.get("latest_vs_previous")
    if isinstance(pair, dict):
        for side in ("sold_between", "newly_listed_between"):
            rows = pair.get(side)
            if isinstance(rows, list) and len(rows) > 3:
                pair[side] = rows[:3]
                pair[side + "_omitted"] = len(rows) - 3
    return shown


async def _call(client, name, args):
    print(f"\n## {name} {args}")
    payload = json.loads(_text(await client.call_tool(name, args)))
    print(json.dumps(_show(payload), ensure_ascii=False, indent=2))
    return payload


async def main() -> None:
    server = mcp_server.build_server(auth_token="")
    async with Client(server) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        print("工具:", ", ".join(names))
        tianyi = await _call(client, "project_sales_summary", {"project": "天熠东方"})
        fengqi = await _call(client, "project_sales_summary", {"project": "绿城凤起潮鸣"})
        junhua = await _call(client, "project_sales_summary", {"project": "保利珺华赋"})
        await _call(client, "project_building_breakdown", {
            "project": "天熠星湖雅苑", "include_units": False,
        })
        await _call(client, "project_sales_history", {"project": "天熠星湖雅苑"})
        refused = await client.call_tool("list_projects", {"district": "吴中区"})
        refused_text = "\n".join(
            getattr(block, "text", "") or "" for block in (refused.content or [])
        )
        print("\n## list_projects 吴中区（应拒绝）")
        print(refused_text)
        if "只查询工业园区" not in refused_text:
            raise SystemExit("园区以外的查询没有被拒绝")
        await _call(client, "search_projects", {"query": "雅"})

    for label, body in (("天熠东方", tianyi), ("绿城凤起潮鸣", fengqi), ("保利珺华赋", junhua)):
        if body.get("need_project") or body.get("need_disambiguation") or body.get("not_found"):
            raise SystemExit(f"{label} 没有查到楼盘: {json.dumps(body, ensure_ascii=False)[:500]}")
        if not body.get("units_tracked"):
            raise SystemExit(f"{label} 套数为 0")
        if "coverage" not in body:
            raise SystemExit(f"{label} 没有 coverage")
    if tianyi.get("district") != "工业园区" or fengqi.get("district") != "工业园区":
        raise SystemExit("结果不是工业园区")
    if fengqi.get("project") != "凤起潮鸣苑":
        raise SystemExit(f"绿城凤起潮鸣没有解析到凤起潮鸣苑: {fengqi.get('project')}")
    if junhua.get("project") != "君华雅筑":
        raise SystemExit("保利珺华赋没有解析到备案名君华雅筑")
    print("\n[ok]",
          "天熠", tianyi["available"], "/", tianyi["units_tracked"],
          "complete=" + str(tianyi["coverage"]["complete"]),
          "| 凤起潮鸣", fengqi["available"], "/", fengqi["units_tracked"],
          "| 珺华赋", junhua["available"], "/", junhua["units_tracked"])


if __name__ == "__main__":
    asyncio.run(main())
