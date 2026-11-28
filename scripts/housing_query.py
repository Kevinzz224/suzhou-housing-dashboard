#!/usr/bin/env python3
"""只读查询：把看板用的 SQLite 聚合成楼盘销售结果。

复用 scripts/serve.py 的楼盘名解析、备案名→推广名、以及「可售列表消失 = 已售」口径，
不重新实现爬虫。数据库由 scripts/webforms_crawl.py 写入。

默认楼盘名来自 scripts/mcp_config.json（天熠东方），也可用环境变量 DEFAULT_PROJECT 覆盖。
数据库路径：HOUSING_DB，否则仓库 data/housing.db。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.request
from datetime import datetime, timedelta

import serve

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))

DISTRICT = {
    "RD001": "姑苏",
    "RD002": "工业园区",
    "RD003": "吴中",
    "RD004": "相城",
    "RD005": "高新",
    "RD008": "吴江",
}
HOUSECLASS = {"1": "住宅", "2": "非住宅"}

SOURCE_URL = (
    "http://spf.zfcjj.suzhou.gov.cn:8089/szfcweb/DataSerach/CanSaleHouseSelectIndex.aspx"
)
CAVEAT = (
    "口径：数据来自苏州市区商品房销售网上管理系统（住建局）可售房源查询，"
    "由本仓库爬虫写入 SQLite。站点只公布未售房源，从列表消失记为「已售/下架」，"
    "没有单独的网签或认购字段。单价是页面「参考单价」（元/㎡），"
    "总价由单价×建筑面积推算（万元），不是备案总价。"
    "套数只覆盖已入库的查询范围（见 scope.monitored_queries），"
    "不在这些条件里的户型不会出现。"
)


class QueryError(Exception):
    """调用方能看懂的查询错误（楼盘对不上、日期不合法、库不存在）。"""


def repo_root() -> str:
    return ROOT


def config_path() -> str:
    return os.environ.get("HOUSING_MCP_CONFIG") or os.path.join(HERE, "mcp_config.json")


def load_config() -> dict:
    path = config_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as e:
        raise QueryError(f"MCP 配置不是合法 JSON：{path} ({e})") from e
    if not isinstance(data, dict):
        raise QueryError(f"MCP 配置必须是 JSON 对象：{path}")
    return data


def default_project_name() -> str:
    env = (os.environ.get("DEFAULT_PROJECT") or "").strip()
    if env:
        return env
    name = (load_config().get("default_project") or "").strip()
    return name or "天熠东方"


def resolve_db_path() -> str:
    env = (os.environ.get("HOUSING_DB") or "").strip()
    if env:
        return os.path.abspath(env)
    configured = (load_config().get("db") or "").strip()
    if configured:
        if not os.path.isabs(configured):
            configured = os.path.join(ROOT, configured)
        return os.path.abspath(configured)
    return os.path.join(ROOT, "data", "housing.db")


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """只读打开爬虫库。文件不存在时抛 QueryError，而不是新建空库。"""
    path = os.path.abspath(db_path or resolve_db_path())
    if not os.path.isfile(path):
        raise QueryError(
            f"找不到数据库 {path}。先跑 scripts/webforms_crawl.py / run_queries.py，或设置 HOUSING_DB。"
        )
    uri = "file:" + urllib.request.pathname2url(path) + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.OperationalError as e:
        raise QueryError(f"无法只读打开数据库 {path}：{e}") from e
    conn.row_factory = sqlite3.Row
    return conn


def _queries_file() -> str:
    return os.path.join(HERE, "queries.json")


def _describe_params(params: dict) -> str:
    district = DISTRICT.get(str(params.get("ddl_qy") or ""), str(params.get("ddl_qy") or "不限区域"))
    house = HOUSECLASS.get(str(params.get("ddl_houseclass") or ""), "用途不限")
    a1 = params.get("txt_Area1") or "不限"
    a2 = params.get("txt_Area2") or "不限"
    pro = (params.get("txt_Pro") or "").strip() or "不限"
    return f"{district} · {house} · 建筑面积 {a1}–{a2}㎡ · 项目名筛选「{pro}」"


def _parse_query(raw) -> dict | None:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def scope_note(conn: sqlite3.Connection, rows: list[dict] | None = None) -> dict:
    monitored = []
    try:
        with open(_queries_file(), encoding="utf-8") as f:
            cfg = json.load(f)
        for q in cfg.get("queries") or []:
            monitored.append({
                "name": q.get("name") or "",
                "description": _describe_params(q.get("params") or {}),
            })
    except (OSError, json.JSONDecodeError):
        monitored.append({"name": "", "description": "未能读取 scripts/queries.json"})

    seen = []
    seen_keys = set()
    for r in rows or []:
        parsed = _parse_query(r.get("query"))
        if not parsed:
            continue
        desc = _describe_params(parsed)
        if desc in seen_keys:
            continue
        seen_keys.add(desc)
        seen.append(desc)

    last = conn.execute("SELECT MAX(taken_at) FROM snapshots").fetchone()
    return {
        "source": "苏州市区商品房销售网上管理系统（住建局）可售房源",
        "source_url": SOURCE_URL,
        "last_crawl": last[0] if last else None,
        "monitored_queries": monitored,
        "this_project_queries": seen,
        "not_in_source": ["网签套数", "认购套数"],
        "sold_means": "可售列表中消失，爬虫记为已售/下架（可能含下架，不单是网签）",
        "price_means": "参考单价，元/㎡；总价 = 单价 × 建筑面积",
    }


def _hit(project: dict, queried: str, used_default: bool, matched_by: str) -> dict:
    return {
        "project": project["project"],
        "display": project.get("display") or project["project"],
        "queried_as": queried,
        "used_default": used_default,
        "matched_by": matched_by,
    }


def resolve_project(conn: sqlite3.Connection, name: str | None) -> dict:
    """把用户说的楼盘名解析成库里的备案名。

    接受备案名、推广名、mcp_config.json 里的别名，以及唯一的部分匹配。
    多个楼盘都沾边时抛 QueryError，避免查错盘。
    """
    raw = (name or "").strip()
    used_default = False
    if not raw:
        raw = default_project_name()
        used_default = True

    projects = serve.api_projects(conn)
    by_project = {p["project"]: p for p in projects}
    by_display: dict[str, list] = {}
    for p in projects:
        by_display.setdefault(p.get("display") or p["project"], []).append(p)

    aliases = load_config().get("aliases") or {}
    if not isinstance(aliases, dict):
        aliases = {}
    target = aliases.get(raw)
    if isinstance(target, str) and target.strip():
        target = target.strip()
        if target in by_project:
            return _hit(by_project[target], raw, used_default, "config_alias")
        disp = by_display.get(target) or []
        if len(disp) == 1:
            return _hit(disp[0], raw, used_default, "config_alias")

    if raw in by_project:
        return _hit(by_project[raw], raw, used_default, "record_name")
    disp = by_display.get(raw) or []
    if len(disp) == 1:
        return _hit(disp[0], raw, used_default, "display_name")

    hits = []
    seen = set()
    for p in projects:
        blob_parts = [p["project"], p.get("display") or ""]
        if any(raw in part or (part and part in raw) for part in blob_parts):
            if p["project"] not in seen:
                seen.add(p["project"])
                hits.append(p)
    if len(hits) == 1:
        return _hit(hits[0], raw, used_default, "partial")
    if len(hits) > 1:
        lines = "、".join(f"{p.get('display') or p['project']}（备案名 {p['project']}）" for p in hits[:12])
        extra = f" 等 {len(hits)} 个" if len(hits) > 12 else ""
        raise QueryError(f"「{raw}」匹配到多个楼盘：{lines}{extra}。请用备案名或推广名收窄。")
    raise QueryError(
        f"库里没有楼盘「{raw}」。可用 list_projects 查看已入库楼盘。"
        "名称用备案名或推广名，例如天熠东方 / 象屿天熠东方 / 天熠星湖雅苑。"
    )


def _project_rows(conn: sqlite3.Connection, canonical: str) -> list[dict]:
    rows = serve.q(conn, "SELECT * FROM listings")
    return [r for r in rows if serve.project_of(r.get("location")) == canonical]


def _split_key(row: dict) -> tuple[str, str, str]:
    """从房源编号解析楼栋、房号、楼层。编号形如 55251.15.101_MD001。"""
    key = str(row.get("key_id") or "")
    head = key.split("_", 1)[0]
    parts = head.split(".")
    building, unit = "", ""
    if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
        building, unit = parts[1], parts[2]
    else:
        m = re.search(r"(\d+)幢(\d+)", row.get("location") or "")
        if m:
            building, unit = m.group(1), m.group(2)
    floor = ""
    if unit.isdigit() and len(unit) >= 3:
        floor = str(int(unit[:-2]))
    elif unit.isdigit():
        floor = unit
    return building or "未知", unit, floor


def _num_key(value: str):
    try:
        return (0, int(value))
    except (TypeError, ValueError):
        return (1, value or "")


def _money_wan(price, area):
    if not price or not area:
        return None
    return round(float(price) * float(area) / 10000, 1)


def _unit(row: dict) -> dict:
    building, unit, floor = _split_key(row)
    price = row.get("price")
    area = row.get("area")
    sold_at = row.get("sold_at")
    return {
        "key_id": row.get("key_id"),
        "building": building,
        "building_label": f"{building}幢" if building != "未知" else "未知楼栋",
        "unit": unit,
        "floor": floor,
        "location": row.get("location"),
        "layout": row.get("layout"),
        "usage": row.get("usage"),
        "area_sqm": area,
        "unit_price": price,
        "total_price_wan": _money_wan(price, area),
        "status": "已售" if sold_at else "可售",
        "sold_at": sold_at,
        "first_seen_at": row.get("first_seen_at"),
        "last_seen_at": row.get("last_seen_at"),
    }


def _address(rows: list[dict]) -> str:
    for r in rows:
        loc = r.get("location") or ""
        if loc:
            return re.sub(r"\d+幢.*$", "", loc).strip()
    return ""


def _price_stats(units: list[dict]) -> dict:
    prices = [u["unit_price"] for u in units if u.get("unit_price")]
    areas = [u["area_sqm"] for u in units if u.get("area_sqm")]
    totals = [u["total_price_wan"] for u in units if u.get("total_price_wan")]
    return {
        "avg_unit_price": round(sum(prices) / len(prices)) if prices else None,
        "min_unit_price": round(min(prices)) if prices else None,
        "max_unit_price": round(max(prices)) if prices else None,
        "avg_area_sqm": round(sum(areas) / len(areas), 1) if areas else None,
        "avg_total_price_wan": round(sum(totals) / len(totals), 1) if totals else None,
    }


def list_projects(conn: sqlite3.Connection) -> dict:
    default = resolve_project(conn, "")
    projects = []
    for p in serve.api_projects(conn):
        projects.append({
            "project": p["project"],
            "display": p.get("display") or p["project"],
            "company": p.get("company") or "",
            "available": p["alive"],
            "sold": p["sold"],
            "units_tracked": p["total"],
            "avg_unit_price": p.get("avg_price"),
            "avg_area_sqm": p.get("avg_area"),
            "sell_through_rate_pct": p.get("sell_rate"),
            "is_default": p["project"] == default["project"],
        })
    return {
        "default_project": default["project"],
        "default_display": default["display"],
        "default_query": default_project_name(),
        "count": len(projects),
        "projects": projects,
        "caveat": CAVEAT,
        "scope": scope_note(conn),
    }


def sales_summary(conn: sqlite3.Connection, project: str = "") -> dict:
    ident = resolve_project(conn, project)
    rows = _project_rows(conn, ident["project"])
    if not rows:
        raise QueryError(f"楼盘「{ident['project']}」没有房源记录。")
    detail = serve.api_project(conn, ident["project"], days=30)
    if not detail:
        raise QueryError(f"楼盘「{ident['project']}」没有房源记录。")

    units = [_unit(r) for r in rows]
    available = [u for u in units if u["status"] == "可售"]
    sold = [u for u in units if u["status"] == "已售"]
    by_building: dict[str, dict] = {}
    for u in units:
        b = by_building.setdefault(u["building"], {
            "building": u["building"],
            "building_label": u["building_label"],
            "available": 0,
            "sold": 0,
            "total": 0,
        })
        b["total"] += 1
        b["sold" if u["status"] == "已售" else "available"] += 1
    buildings = sorted(by_building.values(), key=lambda b: _num_key(b["building"]))

    layouts: dict[str, int] = {}
    for u in available:
        layouts[u.get("layout") or "未知"] = layouts.get(u.get("layout") or "未知", 0) + 1

    prices = _price_stats(available)
    recent_sold = []
    for u in sorted(sold, key=lambda x: x.get("sold_at") or "", reverse=True)[:10]:
        recent_sold.append({
            "location": u["location"],
            "building_label": u["building_label"],
            "unit": u["unit"],
            "area_sqm": u["area_sqm"],
            "unit_price": u["unit_price"],
            "total_price_wan": u["total_price_wan"],
            "sold_at": (u.get("sold_at") or "")[:10],
        })

    return {
        "project": ident["project"],
        "display": ident["display"],
        "queried_as": ident["queried_as"],
        "matched_by": ident["matched_by"],
        "company": rows[0].get("company") or "",
        "address": _address(rows),
        "available": len(available),
        "sold": len(sold),
        "units_tracked": len(units),
        "sell_through_rate_pct": detail["sell_rate"],
        **prices,
        "sold_7d": detail["sold_7d"],
        "sold_30d": detail["sold_30d"],
        "new_7d": detail["new_7d"],
        "new_30d": detail["new_30d"],
        "sold_per_day_7d": detail["sold_rate_7d"],
        "sold_per_day_30d": detail["sold_rate_30d"],
        "amount_30d_wan": detail["amount_30d_wan"],
        "days_to_clear": detail["days_to_clear"],
        "available_layouts": layouts,
        "buildings": buildings,
        "recent_sold": recent_sold,
        "wangqian_count": None,
        "rengou_count": None,
        "caveat": CAVEAT,
        "scope": scope_note(conn, rows),
    }


def building_breakdown(conn: sqlite3.Connection, project: str = "", include_units: bool = True) -> dict:
    ident = resolve_project(conn, project)
    rows = _project_rows(conn, ident["project"])
    if not rows:
        raise QueryError(f"楼盘「{ident['project']}」没有房源记录。")
    units = [_unit(r) for r in rows]
    grouped: dict[str, list] = {}
    for u in units:
        grouped.setdefault(u["building"], []).append(u)

    buildings = []
    for building, group in sorted(grouped.items(), key=lambda kv: _num_key(kv[0])):
        group.sort(key=lambda u: _num_key(u.get("unit") or ""))
        available = [u for u in group if u["status"] == "可售"]
        sold = [u for u in group if u["status"] == "已售"]
        item = {
            "building": building,
            "building_label": group[0]["building_label"],
            "available": len(available),
            "sold": len(sold),
            "total": len(group),
            **_price_stats(available),
            "layouts": sorted({u.get("layout") or "未知" for u in group}),
        }
        if include_units:
            item["units"] = group
        buildings.append(item)

    return {
        "project": ident["project"],
        "display": ident["display"],
        "queried_as": ident["queried_as"],
        "company": rows[0].get("company") or "",
        "address": _address(rows),
        "available": sum(b["available"] for b in buildings),
        "sold": sum(b["sold"] for b in buildings),
        "units_tracked": len(units),
        "include_units": bool(include_units),
        "buildings": buildings,
        "caveat": CAVEAT,
        "scope": scope_note(conn, rows),
    }


def _parse_day(value: str, label: str) -> str:
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as e:
        raise QueryError(f"{label} 须为 YYYY-MM-DD，收到 {value!r}") from e


def _date_window(date_from: str, date_to: str) -> tuple[str, str]:
    today = serve.now_cn().strftime("%Y-%m-%d")
    end = _parse_day(date_to.strip(), "date_to") if (date_to or "").strip() else today
    if (date_from or "").strip():
        start = _parse_day(date_from.strip(), "date_from")
    else:
        start = (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
    if start > end:
        raise QueryError("date_from 不能晚于 date_to")
    return start, end


def _alive_at(rows: list[dict], taken_at: str) -> int:
    alive = 0
    for r in rows:
        first_seen = r.get("first_seen_at") or ""
        sold_at = r.get("sold_at") or ""
        if first_seen and first_seen <= taken_at and (not sold_at or sold_at > taken_at):
            alive += 1
    return alive


def _snapshot_times(conn: sqlite3.Connection) -> list[str]:
    return [
        r["taken_at"]
        for r in serve.q(conn, "SELECT DISTINCT taken_at FROM snapshots ORDER BY taken_at")
        if r.get("taken_at")
    ]


def _brief_change(row: dict) -> dict:
    u = _unit(row)
    return {
        "location": u["location"],
        "building_label": u["building_label"],
        "unit": u["unit"],
        "layout": u["layout"],
        "area_sqm": u["area_sqm"],
        "unit_price": u["unit_price"],
        "total_price_wan": u["total_price_wan"],
        "sold_at": u["sold_at"],
        "first_seen_at": u["first_seen_at"],
    }


def sales_history(
    conn: sqlite3.Connection,
    project: str = "",
    date_from: str = "",
    date_to: str = "",
) -> dict:
    """日期范围内的存量曲线，以及最近两次抓取快照的套数差和期间成交/新挂。"""
    ident = resolve_project(conn, project)
    rows = _project_rows(conn, ident["project"])
    if not rows:
        raise QueryError(f"楼盘「{ident['project']}」没有房源记录。")
    start, end = _date_window(date_from, date_to)
    times = _snapshot_times(conn)
    in_range = [t for t in times if start <= t[:10] <= end]

    daily = []
    by_day: dict[str, str] = {}
    for t in in_range:
        by_day[t[:10]] = t  # 同一天保留最后一次抓取
    for day, taken_at in by_day.items():
        daily.append({"date": day, "taken_at": taken_at, "available": _alive_at(rows, taken_at)})

    def _in_open_interval(value: str | None, lo: str | None, hi: str) -> bool:
        if not value:
            return False
        if lo and not (lo < value <= hi):
            return False
        if not lo and not (start <= value[:10] <= end):
            return False
        return True

    latest_vs_previous = None
    if in_range:
        # 同一次抓取会为每条查询各写一条快照（往往只隔几秒）。
        # 「上一次」取上一天的最后一条，而不是同一轮里的另一条查询。
        latest = in_range[-1]
        earlier_days = [t for t in times if t[:10] < latest[:10]]
        prev = earlier_days[-1] if earlier_days else None
        sold_between = []
        listed_between = []
        if prev:
            for r in rows:
                if _in_open_interval(r.get("sold_at"), prev, latest):
                    sold_between.append(_brief_change(r))
                if _in_open_interval(r.get("first_seen_at"), prev, latest):
                    listed_between.append(_brief_change(r))
        alive_latest = _alive_at(rows, latest)
        alive_prev = _alive_at(rows, prev) if prev else None
        latest_vs_previous = {
            "previous": None if not prev else {
                "taken_at": prev,
                "available": alive_prev,
                "inside_range": start <= prev[:10] <= end,
            },
            "latest": {"taken_at": latest, "available": alive_latest},
            "available_delta": None if alive_prev is None else alive_latest - alive_prev,
            "sold_between": sold_between,
            "newly_listed_between": listed_between,
            "compared_as": "上一自然日最后一次抓取 vs 区间内最后一次抓取",
        }

    sold_in_range = []
    listed_in_range = []
    for r in rows:
        sold_at = r.get("sold_at") or ""
        first_seen = r.get("first_seen_at") or ""
        if sold_at and start <= sold_at[:10] <= end:
            sold_in_range.append(_brief_change(r))
        if first_seen and start <= first_seen[:10] <= end:
            listed_in_range.append(_brief_change(r))
    sold_in_range.sort(key=lambda u: u.get("sold_at") or "")
    listed_in_range.sort(key=lambda u: u.get("first_seen_at") or "")

    note = None
    if not in_range:
        note = f"{start} 至 {end} 之间没有抓取快照。成交明细仍按 sold_at / first_seen_at 落在该区间统计。"

    return {
        "project": ident["project"],
        "display": ident["display"],
        "queried_as": ident["queried_as"],
        "date_from": start,
        "date_to": end,
        "snapshot_count": len(in_range),
        "daily": daily,
        "latest_vs_previous": latest_vs_previous,
        "sold_in_range": sold_in_range,
        "newly_listed_in_range": listed_in_range,
        "note": note,
        "caveat": CAVEAT,
        "scope": scope_note(conn, rows),
    }
