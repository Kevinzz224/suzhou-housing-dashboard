#!/usr/bin/env python3
"""楼盘销售查询。只读本地 SQLite，不访问住建局。

数据由仓库里的每日爬虫写入 data/housing.db。这里复用 scripts/serve.py 的
楼盘名、推广名和「可售列表消失 = 已售」。只覆盖工业园区。

没有默认楼盘。project 必须由调用方给出。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import urllib.request
from datetime import datetime, timedelta

import live_lookup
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
    "口径：读的是本仓库每日抓取写进 SQLite 的工业园区住宅数据，这次查询没有访问住建局。"
    "站点只公布未售房源，从列表消失记为已售/下架，没有网签或认购字段。"
    "单价是页面「参考单价」（元/㎡），总价由单价×建筑面积推算（万元），不是备案总价。"
    "当前每日任务主要是工业园区住宅 140–180㎡（另有珺华赋 180㎡ 以上）。"
    "是不是全户型、哪一次抓取、带了什么筛选，看 coverage。"
)

_LOCK = threading.Lock()
_RETRY_COOLDOWN_MIN = 30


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


def stale_hours() -> float:
    env = (os.environ.get("HOUSING_STALE_HOURS") or "").strip()
    if env:
        try:
            return float(env)
        except ValueError as e:
            raise QueryError("HOUSING_STALE_HOURS 必须是数字") from e
    try:
        return float(load_config().get("stale_hours") or 36)
    except (TypeError, ValueError) as e:
        raise QueryError("mcp_config.json 的 stale_hours 必须是数字") from e


def _aliases() -> dict:
    raw = load_config().get("aliases") or {}
    return raw if isinstance(raw, dict) else {}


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


def _refresh_mode(value: str | None) -> str:
    mode = (value or "auto").strip().lower()
    if mode not in ("auto", "never", "force"):
        raise QueryError("refresh 只能是 auto、never 或 force")
    return mode


def _district_code_arg(value: str | None) -> str:
    """空串表示工业园区。其他区域会抛 QueryError。"""
    try:
        return live_lookup.normalize_district(value)
    except live_lookup.LiveLookupError as e:
        raise QueryError(str(e)) from e


def _district_of_row(row: dict) -> str:
    parsed = _parse_query(row.get("query")) or {}
    code = str(parsed.get("ddl_qy") or "")
    if code in live_lookup.DISTRICT_BY_CODE:
        return code
    loc = row.get("location") or ""
    for dist_code, _label, aliases in live_lookup.DISTRICTS:
        if any(alias and alias in loc for alias in aliases):
            return dist_code
    return ""


def _groups(conn: sqlite3.Connection) -> dict[tuple[str, str], list[dict]]:
    buckets: dict[tuple[str, str], list[dict]] = {}
    for row in serve.q(conn, "SELECT * FROM listings"):
        name = serve.project_of(row.get("location"))
        if not name or name == "未知":
            continue
        buckets.setdefault((name, _district_of_row(row)), []).append(row)
    return buckets


def _display(name: str) -> str:
    return serve.apply_alias(name, serve._load_alias())


def _company(rows: list[dict]) -> str:
    counts: dict[str, int] = {}
    for row in rows:
        company = (row.get("company") or "").strip()
        if company:
            counts[company] = counts.get(company, 0) + 1
    if not counts:
        return ""
    return max(counts, key=counts.get)


def _area_text(params: dict) -> str | None:
    low = str(params.get("txt_Area1") or "").strip()
    high = str(params.get("txt_Area2") or "").strip()
    if not low and not high:
        return None
    return f"{low or '不限'}–{high or '不限'}㎡"


def _specific(params: dict, name: str) -> bool:
    pro = str(params.get("txt_Pro") or "").strip()
    return bool(pro) and (pro == name or pro in name or name in pro)


def _parse_stamp(value: str | None):
    if not value:
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _minutes_ago(stamp: str | None) -> float | None:
    parsed = _parse_stamp(stamp)
    if not parsed:
        return None
    return (serve.now_cn() - parsed).total_seconds() / 60


def _is_fresh(stamp: str | None) -> bool:
    age = _minutes_ago(stamp)
    if age is None:
        return False
    return age <= stale_hours() * 60


def _snapshot_rows(conn: sqlite3.Connection) -> list[dict]:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(snapshots)")}
    note_sql = ", note" if "note" in cols else ""
    rows = serve.q(
        conn,
        f"SELECT taken_at, query, fetched, dtot{note_sql} FROM snapshots ORDER BY taken_at",
    )
    out = []
    for row in rows:
        params = _parse_query(row.get("query")) or {}
        note = {}
        if row.get("note"):
            try:
                note = json.loads(row["note"])
            except json.JSONDecodeError:
                note = {}
        out.append({
            "taken_at": row.get("taken_at"),
            "params": params,
            "fetched": row.get("fetched"),
            "dtot": row.get("dtot"),
            "failed_pages": note.get("failed_pages") or [],
            "truncated": bool(note.get("truncated")),
            "partial_reason": note.get("partial_reason") or "",
        })
    return out


def _coverage(conn: sqlite3.Connection, name: str, code: str, rows: list[dict]) -> dict:
    matched = []
    for snap in _snapshot_rows(conn):
        params = snap["params"]
        if code and params.get("ddl_qy") and params.get("ddl_qy") != code:
            continue
        if _specific(params, name):
            matched.append(snap)
    best = None
    for snap in matched:
        if not _area_text(snap["params"]):
            best = snap
    if best is None and matched:
        best = matched[-1]

    area = None
    complete = False
    reason = None
    site_total = None
    fetched = None
    failed: list = []
    taken = None
    project_specific = False
    if best:
        project_specific = True
        taken = best["taken_at"]
        fetched = best.get("fetched")
        site_total = best.get("dtot") or None
        failed = best.get("failed_pages") or []
        area = _area_text(best["params"])
        if area:
            complete = False
            reason = f"最近一次按项目名的抓取仍带建筑面积 {area}"
            site_total = None
        elif failed or best.get("truncated"):
            complete = False
            reason = best.get("partial_reason") or f"翻页失败：{failed}"
        elif site_total and fetched == site_total:
            complete = True
        elif site_total and fetched != site_total:
            complete = False
            reason = f"入库 {fetched} 条，站点报可售 {site_total} 条"
        else:
            complete = False
            reason = "页面没有给出总条数，不能确认是否抓全"
    else:
        queries = [_parse_query(row.get("query")) or {} for row in rows]
        areas = [text for text in (_area_text(q) for q in queries) if text]
        if areas:
            area = areas[0]
            reason = f"库里这些房源来自带建筑面积 {area} 的批量抓取，不是该楼盘全量可售"
        else:
            reason = "没有按项目名抓取的快照，无法确认是否全量"

    last_seen = max((row.get("last_seen_at") or "" for row in rows), default="")
    stamp = taken or last_seen
    return {
        "district": live_lookup.district_label(code),
        "district_code": code,
        "usage": "住宅",
        "area_filter": area,
        "project_specific": project_specific,
        "complete": complete,
        "partial_reason": None if complete else reason,
        "site_reported_available": site_total,
        "fetched_rows": fetched,
        "failed_pages": failed,
        "last_crawl": taken,
        "last_seen_at": last_seen or None,
        "fresh": _is_fresh(stamp),
        "stale_hours": stale_hours(),
    }


def _candidate(conn, name, code, rows, score, match) -> dict:
    units = [_unit(row) for row in rows]
    available = sum(1 for unit in units if unit["status"] == "可售")
    sold = len(units) - available
    return {
        "project": name,
        "display": _display(name),
        "district": live_lookup.district_label(code),
        "district_code": code,
        "address": _address(rows),
        "company": _company(rows),
        "available": available,
        "sold": sold,
        "units_tracked": len(units),
        "score": score,
        "match": match,
        "coverage": _coverage(conn, name, code, rows),
    }


def _public_candidate(item: dict) -> dict:
    return {key: item[key] for key in (
        "project", "display", "district", "district_code", "address", "company",
        "available", "sold", "units_tracked", "match", "coverage",
    ) if key in item}


def _score(query: str, name: str) -> tuple[int, str]:
    display = _display(name)
    target = str(_aliases().get(query) or "").strip()
    if query == name or query == display:
        return 100, "exact"
    if target and target in (name, display):
        return 100, "alias"
    if query and (query in name or (display and query in display)):
        return 70, "partial"
    if (name and name in query) or (display and len(display) >= 2 and display in query):
        return 60, "partial"
    return 0, ""


def search_local(conn: sqlite3.Connection, query: str, district_code: str | None) -> list[dict]:
    found = []
    for (name, code), rows in _groups(conn).items():
        if district_code and code != district_code:
            continue
        score, match = _score(query, name)
        if not score:
            continue
        found.append(_candidate(conn, name, code, rows, score, match))
    found.sort(key=lambda item: (-item["score"], -item["available"], item["project"]))
    return found


def _choose(hits: list[dict]) -> dict | None:
    if not hits:
        return None
    top = max(item["score"] for item in hits)
    best = [item for item in hits if item["score"] == top]
    if len(best) == 1 and (top >= 100 or len(hits) == 1):
        return best[0]
    return None


def _need_project() -> dict:
    return {
        "need_project": True,
        "message": "请提供楼盘名（备案名、推广名或别名）。没有默认楼盘。可先用 search_projects 或 list_projects。",
    }


def _ambiguous(query: str, hits: list[dict]) -> dict:
    return {
        "need_disambiguation": True,
        "query": query,
        "message": f"「{query}」在工业园区对应多个楼盘。请改用完整备案名或推广名。",
        "candidates": [_public_candidate(item) for item in hits[:20]],
        "candidate_count": len(hits),
    }


def _rows_of(conn, name: str, code: str) -> list[dict]:
    return _groups(conn).get((name, code), [])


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
        if not loc:
            continue
        loc = re.sub(r"\d+幢.*$", "", loc).strip()
        return re.sub(r"\d+$", "", loc).strip()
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


def _within(value: str | None, days: int) -> bool:
    parsed = _parse_stamp(value)
    if not parsed:
        return False
    return (serve.now_cn() - parsed).days < days


def _summary_from(conn, chosen: dict, queried: str) -> dict:
    rows = _rows_of(conn, chosen["project"], chosen["district_code"])
    units = [_unit(row) for row in rows]
    available = [unit for unit in units if unit["status"] == "可售"]
    sold = [unit for unit in units if unit["status"] == "已售"]
    by_building: dict[str, dict] = {}
    for unit in units:
        bucket = by_building.setdefault(unit["building"], {
            "building": unit["building"],
            "building_label": unit["building_label"],
            "available": 0,
            "sold": 0,
            "total": 0,
        })
        bucket["total"] += 1
        bucket["sold" if unit["status"] == "已售" else "available"] += 1
    sold7 = [unit for unit in sold if _within(unit.get("sold_at"), 7)]
    sold30 = [unit for unit in sold if _within(unit.get("sold_at"), 30)]
    new7 = [unit for unit in units if _within(unit.get("first_seen_at"), 7)]
    new30 = [unit for unit in units if _within(unit.get("first_seen_at"), 30)]
    rate7 = round(len(sold7) / 7, 2)
    rate30 = round(len(sold30) / 30, 2)
    amount30 = sum((unit.get("total_price_wan") or 0) for unit in sold30)
    layouts: dict[str, int] = {}
    for unit in available:
        key = unit.get("layout") or "未知"
        layouts[key] = layouts.get(key, 0) + 1
    recent = []
    for unit in sorted(sold, key=lambda item: item.get("sold_at") or "", reverse=True)[:10]:
        recent.append({
            "location": unit["location"],
            "building_label": unit["building_label"],
            "unit": unit["unit"],
            "area_sqm": unit["area_sqm"],
            "unit_price": unit["unit_price"],
            "total_price_wan": unit["total_price_wan"],
            "sold_at": (unit.get("sold_at") or "")[:10],
        })
    total = len(units)
    return {
        "project": chosen["project"],
        "display": chosen["display"],
        "queried_as": queried,
        "matched_by": chosen.get("match"),
        "district": chosen["district"],
        "district_code": chosen["district_code"],
        "company": chosen["company"],
        "address": chosen["address"],
        "available": len(available),
        "sold": len(sold),
        "units_tracked": total,
        "sell_through_rate_pct": round(len(sold) / total * 100, 1) if total else 0,
        **_price_stats(available),
        "sold_7d": len(sold7),
        "sold_30d": len(sold30),
        "new_7d": len(new7),
        "new_30d": len(new30),
        "sold_per_day_7d": rate7,
        "sold_per_day_30d": rate30,
        "amount_30d_wan": round(amount30, 1),
        "days_to_clear": round(len(available) / rate7) if rate7 else None,
        "available_layouts": layouts,
        "buildings": sorted(by_building.values(), key=lambda item: _num_key(item["building"])),
        "recent_sold": recent,
        "wangqian_count": None,
        "rengou_count": None,
        "coverage": _coverage(conn, chosen["project"], chosen["district_code"], rows),
        "caveat": CAVEAT,
    }


def _breakdown_from(conn, chosen: dict, queried: str, include_units: bool) -> dict:
    rows = _rows_of(conn, chosen["project"], chosen["district_code"])
    units = [_unit(row) for row in rows]
    grouped: dict[str, list] = {}
    for unit in units:
        grouped.setdefault(unit["building"], []).append(unit)
    buildings = []
    for building, group in sorted(grouped.items(), key=lambda item: _num_key(item[0])):
        group.sort(key=lambda unit: _num_key(unit.get("unit") or ""))
        available = [unit for unit in group if unit["status"] == "可售"]
        sold = [unit for unit in group if unit["status"] == "已售"]
        item = {
            "building": building,
            "building_label": group[0]["building_label"],
            "available": len(available),
            "sold": len(sold),
            "total": len(group),
            **_price_stats(available),
            "layouts": sorted({unit.get("layout") or "未知" for unit in group}),
        }
        if include_units:
            item["units"] = group
        buildings.append(item)
    return {
        "project": chosen["project"],
        "display": chosen["display"],
        "queried_as": queried,
        "district": chosen["district"],
        "company": chosen["company"],
        "address": chosen["address"],
        "available": sum(item["available"] for item in buildings),
        "sold": sum(item["sold"] for item in buildings),
        "units_tracked": len(units),
        "include_units": bool(include_units),
        "buildings": buildings,
        "coverage": _coverage(conn, chosen["project"], chosen["district_code"], rows),
        "caveat": CAVEAT,
    }


def _attach_live(body: dict, prepared: dict) -> dict:
    body["source"] = "本地数据库（每日抓取，本次未访问住建局）"
    return body


def _should_crawl(chosen: dict | None, mode: str) -> bool:
    if mode == "force":
        return True
    if mode == "never":
        return False
    if chosen is None:
        return True
    cov = chosen["coverage"]
    if cov.get("complete") and cov.get("fresh"):
        return False
    age = _minutes_ago(cov.get("last_crawl"))
    if cov.get("project_specific") and not cov.get("complete") and age is not None and age < _RETRY_COOLDOWN_MIN:
        return False
    return True


def _names_for_live(raw: str, chosen: dict | None) -> list[str]:
    names = []
    if chosen:
        names.append(chosen["project"])
    target = str(_aliases().get(raw) or "").strip()
    if target:
        names.append(target)
    names.append(raw)
    out = []
    for name in names:
        if name and name not in out:
            out.append(name)
    return out


def _previews_from_probes(probes: list[dict]) -> list[dict]:
    grouped: dict[tuple[str, str], list] = {}
    totals: dict[tuple[str, str], int | None] = {}
    for probe in probes:
        code = probe.get("district_code") or ""
        for row in probe.get("rows") or []:
            name = serve.project_of(row.get("location"))
            if not name or name == "未知":
                continue
            grouped.setdefault((name, code), []).append(row)
            totals[(name, code)] = probe.get("total")
    previews = []
    for (name, code), rows in grouped.items():
        previews.append({
            "project": name,
            "display": _display(name),
            "district": live_lookup.district_label(code),
            "district_code": code,
            "address": _address(rows),
            "company": _company(rows),
            "available": None,
            "sold": None,
            "units_tracked": None,
            "seen_on_first_page": len(rows),
            "site_reported_available": totals.get((name, code)),
            "match": "live",
            "cached": False,
        })
    return previews


def _live_fill(*_args, **_kwargs):
    """查询路径禁止打开住建局。每日爬虫负责更新数据库。"""
    raise QueryError("查询只读本地每日抓取的数据库，不会访问住建局。")


def ensure_loaded(project: str, district: str = "") -> dict:
    """从本地库选定唯一楼盘。不访问住建局。"""
    raw = (project or "").strip()
    if not raw:
        return _need_project()
    code = _district_code_arg(district)
    conn = connect()
    try:
        hits = search_local(conn, raw, code)
    finally:
        conn.close()
    chosen = _choose(hits)
    if chosen is None and hits:
        return _ambiguous(raw, hits)
    if not chosen:
        return {
            "not_found": True,
            "query": raw,
            "district": "工业园区",
            "message": (
                f"本地库里没有工业园区楼盘「{raw}」。"
                "数据来自每日抓取，这次查询不会访问住建局。"
                "可先用 search_projects 或 list_projects 看已入库的名字。"
            ),
        }
    return {"selected": chosen, "queried_as": raw}


def _selected_rows(prepared: dict):
    if "selected" not in prepared:
        return prepared, None
    chosen = prepared["selected"]
    conn = connect()
    try:
        hits = search_local(conn, chosen["project"], chosen.get("district_code") or None)
        picked = _choose(hits) or (hits[0] if len(hits) == 1 else None)
        if not picked:
            conn.close()
            return {
                "not_found": True,
                "query": prepared.get("queried_as") or chosen["project"],
                "message": "补抓之后仍对不上楼盘名。",
            }, None
        return None, (conn, picked)
    except Exception:
        conn.close()
        raise


def list_projects(district: str = "") -> dict:
    code = _district_code_arg(district)
    conn = connect()
    try:
        projects = []
        for (name, dist), rows in _groups(conn).items():
            if code and dist != code:
                continue
            projects.append(_public_candidate(_candidate(conn, name, dist, rows, 0, "listed")))
    finally:
        conn.close()
    projects.sort(key=lambda item: (-(item.get("available") or 0), item["project"]))
    return {
        "count": len(projects),
        "district": live_lookup.district_label(code) if code else "",
        "projects": projects,
        "caveat": CAVEAT,
    }


def search_projects(query: str, district: str = "") -> dict:
    raw = (query or "").strip()
    if not raw:
        return {
            "need_project": True,
            "message": "search_projects 需要楼盘名关键字。要浏览已入库楼盘，用 list_projects。",
        }
    code = _district_code_arg(district)
    conn = connect()
    try:
        hits = search_local(conn, raw, code)
    finally:
        conn.close()
    chosen = _choose(hits)
    return {
        "query": raw,
        "district": "工业园区",
        "selected": _public_candidate(chosen) if chosen else None,
        "candidates": [_public_candidate(item) for item in hits[:20]],
        "candidate_count": len(hits),
        "source": "本地数据库（每日抓取）",
        "not_found": not hits,
        "message": None if hits else f"本地库里没有工业园区楼盘「{raw}」。这次查询没有访问住建局。",
    }


def sales_summary(project: str, district: str = "") -> dict:
    prepared = ensure_loaded(project, district)
    if "selected" not in prepared:
        return prepared
    err, pair = _selected_rows(prepared)
    if err:
        return err
    conn, picked = pair
    try:
        body = _summary_from(conn, picked, prepared.get("queried_as") or project)
    finally:
        conn.close()
    return _attach_live(body, prepared)


def building_breakdown(project: str, district: str = "", include_units: bool = True) -> dict:
    prepared = ensure_loaded(project, district)
    if "selected" not in prepared:
        return prepared
    err, pair = _selected_rows(prepared)
    if err:
        return err
    conn, picked = pair
    try:
        body = _breakdown_from(conn, picked, prepared.get("queried_as") or project, include_units)
    finally:
        conn.close()
    return _attach_live(body, prepared)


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


def _history_from(conn, chosen: dict, queried: str, date_from: str, date_to: str) -> dict:
    rows = _rows_of(conn, chosen["project"], chosen["district_code"])
    if not rows:
        raise QueryError(f"楼盘「{chosen['project']}」没有房源记录。")
    start, end = _date_window(date_from, date_to)
    first_seen = min((row.get("first_seen_at") or "9999") for row in rows)
    times = [stamp for stamp in _snapshot_times(conn) if stamp >= first_seen]
    in_range = [stamp for stamp in times if start <= stamp[:10] <= end]

    by_day: dict[str, str] = {}
    for stamp in in_range:
        by_day[stamp[:10]] = stamp
    daily = [
        {"date": day, "taken_at": taken_at, "available": _alive_at(rows, taken_at)}
        for day, taken_at in by_day.items()
    ]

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
        latest = in_range[-1]
        earlier_days = [stamp for stamp in times if stamp[:10] < latest[:10]]
        prev = earlier_days[-1] if earlier_days else None
        sold_between = []
        listed_between = []
        if prev:
            for row in rows:
                if _in_open_interval(row.get("sold_at"), prev, latest):
                    sold_between.append(_brief_change(row))
                if _in_open_interval(row.get("first_seen_at"), prev, latest):
                    listed_between.append(_brief_change(row))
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
    for row in rows:
        sold_at = row.get("sold_at") or ""
        seen = row.get("first_seen_at") or ""
        if sold_at and start <= sold_at[:10] <= end:
            sold_in_range.append(_brief_change(row))
        if seen and start <= seen[:10] <= end:
            listed_in_range.append(_brief_change(row))
    sold_in_range.sort(key=lambda unit: unit.get("sold_at") or "")
    listed_in_range.sort(key=lambda unit: unit.get("first_seen_at") or "")
    note = None
    if not in_range:
        note = f"{start} 至 {end} 之间没有这个楼盘入库之后的抓取快照。"
    return {
        "project": chosen["project"],
        "display": chosen["display"],
        "queried_as": queried,
        "district": chosen["district"],
        "date_from": start,
        "date_to": end,
        "tracked_since": first_seen,
        "snapshot_count": len(in_range),
        "daily": daily,
        "latest_vs_previous": latest_vs_previous,
        "sold_in_range": sold_in_range,
        "newly_listed_in_range": listed_in_range,
        "note": note,
        "history_limit": "曲线只统计每日爬虫已经写入本地库的房源，不另去住建局现查。",
        "coverage": _coverage(conn, chosen["project"], chosen["district_code"], rows),
        "caveat": CAVEAT,
    }


def sales_history(project: str, district: str = "", date_from: str = "", date_to: str = "") -> dict:
    prepared = ensure_loaded(project, district)
    if "selected" not in prepared:
        return prepared
    err, pair = _selected_rows(prepared)
    if err:
        return err
    conn, picked = pair
    try:
        body = _history_from(conn, picked, prepared.get("queried_as") or project, date_from, date_to)
    finally:
        conn.close()
    return _attach_live(body, prepared)
