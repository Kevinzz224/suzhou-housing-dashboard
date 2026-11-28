#!/usr/bin/env python3
"""按项目名向住建局可售房源页做一次查询，并写入现有 SQLite。

只查工业园区（RD002）。复用 webforms_crawl.py 的会话、解析和入库。
站点拒绝「只选区域、不填项目名」的查询（页面写「数据记录数太多」），
所以这里始终带 txt_Pro，不带面积区间。

第一页必须走 fetch_page：站点经常先回「出错了」，重试后才有表格。
抓不全时只入库已拿到的行，不做消失判定，避免把没爬到的房子记成已售。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time

import webforms_crawl as wf

HERE = os.path.dirname(os.path.abspath(__file__))

# (代码, 展示名, 接受的叫法)
DISTRICTS = [
    ("RD002", "工业园区", ("工业园区", "园区")),
    ("RD003", "吴中区", ("吴中区", "吴中")),
    ("RD004", "相城区", ("相城区", "相城")),
    ("RD005", "高新区", ("高新区", "高新", "虎丘区", "虎丘")),
    ("RD001", "姑苏区", ("姑苏区", "姑苏")),
    ("RD008", "吴江区", ("吴江区", "吴江")),
]
DISTRICT_BY_CODE = {code: label for code, label, _ in DISTRICTS}
# 这个服务只覆盖工业园区。其他区的代码留在表里，只为了识别并拒绝。
SIP_CODE = "RD002"

# 单项目全量超过这个页数就放弃自动翻页（约 20 条/页）。
MAX_PAGES = 40
PAGE_PAUSE = 0.8
PAGE_ATTEMPTS = 3


class LiveLookupError(Exception):
    """站点拒绝、网络失败，或项目名宽到没法安全抓全。"""


def district_label(code: str | None) -> str:
    if not code:
        return ""
    return DISTRICT_BY_CODE.get(code, code)


def normalize_district(value: str | None) -> str:
    """只接受工业园区。空串也是工业园区。其他区域直接拒绝。"""
    raw = (value or "").strip()
    if not raw or raw in ("工业园区", "园区", SIP_CODE):
        return SIP_CODE
    raise LiveLookupError(f"只查询工业园区，不查询「{raw}」。")


def load_site(cookie_jar: str | None = None) -> wf.Site:
    path = os.path.join(HERE, "sites", "suzhou.json")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    return wf.Site(cfg, cookie_jar=cookie_jar)


def _params(district_code: str, project_name: str) -> dict:
    # 不传面积、总价、公司名。空字符串会被站点当成「筛选失效」。
    return {
        "ddl_qy": district_code,
        "ddl_houseclass": "1",
        "rb_HF_CODE": "-1",
        "txt_Pro": project_name,
    }


def _page_count(page: str, total: int | None, page_rows: int) -> int:
    m = re.search(r"共\s*(\d+)\s*页", wf.visible_text(page))
    if m:
        return max(1, int(m.group(1)))
    if total and page_rows:
        return max(1, (total + page_rows - 1) // page_rows)
    return 1


def _too_many(page: str) -> bool:
    return "数据记录数太多" in wf.visible_text(page)


def probe_once(site: wf.Site, district_code: str, project_name: str) -> dict:
    """第一页。必须用 fetch_page：手写的单次 POST 经常只得到「出错了」，重试后才有表。"""
    district_code = normalize_district(district_code)
    params = _params(district_code, project_name)
    try:
        page = site.fetch_page(params)
    except Exception as e:
        message = str(e)
        if "空结果" in message:
            return {
                "district_code": district_code,
                "district": district_label(district_code),
                "project_query": project_name,
                "params": params,
                "too_many": False,
                "total": 0,
                "rows": [],
                "pages": 0,
                "page_html": "",
                "fields": {},
            }
        raise LiveLookupError(f"住建局查询失败：{message}") from e
    rows = site.parse_rows(page)
    total = site.total_count(page)
    return {
        "district_code": district_code,
        "district": district_label(district_code),
        "project_query": project_name,
        "params": params,
        "too_many": _too_many(page),
        "total": total,
        "rows": rows,
        "pages": _page_count(page, total, len(rows)) if rows else 0,
        "page_html": page,
        "fields": wf.hidden_fields(page),
    }


def _fetch_indexed(site, params, page_idx, prev_fields):
    last = None
    for attempt in range(PAGE_ATTEMPTS):
        try:
            page = site.fetch_page(params, page_idx=page_idx, prev_fields=prev_fields, retries=1)
            rows = site.parse_rows(page)
            if rows:
                return page, rows
            last = RuntimeError("这一页没有解析到房源")
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(PAGE_PAUSE * (attempt + 1))
    raise RuntimeError(str(last) if last else "翻页失败")


def crawl_project(db_path: str, project_name: str, district_code: str, *,
                  probe: dict | None = None) -> dict:
    """把某个区、某个备案名的可售房源翻页入库。返回覆盖情况，不抛「抓不全」。"""
    project_name = (project_name or "").strip()
    if not project_name:
        raise LiveLookupError("项目名是空的")
    district_code = normalize_district(district_code) or district_code
    if district_code not in DISTRICT_BY_CODE:
        raise LiveLookupError(f"区域代码无效：{district_code}")

    jar = tempfile.mktemp(prefix="wf_live_", suffix=".txt")
    site = load_site(jar)
    params = _params(district_code, project_name)
    qkey = wf.query_key(params)

    if probe is None or probe.get("project_query") != project_name or probe.get("district_code") != district_code:
        first = probe_once(site, district_code, project_name)
    else:
        first = probe
    if first.get("too_many"):
        raise LiveLookupError(
            f"住建局拒绝了「{district_label(district_code)} / {project_name}」："
            "数据记录数太多。请换更完整的备案名。"
        )
    rows = list(first.get("rows") or [])
    if not rows:
        return _empty_coverage(project_name, district_code, "这个区域的可售列表里没有该项目名")

    total = first.get("total")
    pages = int(first.get("pages") or 1)
    truncated = pages > MAX_PAGES
    if truncated:
        pages = MAX_PAGES
    failed: list[int] = []
    prev_fields = first.get("fields") or {}
    seen = {r.get(site.key_field) for r in rows if r.get(site.key_field)}
    all_rows = list(rows)

    for idx in range(1, pages):
        time.sleep(PAGE_PAUSE)
        try:
            page, got = _fetch_indexed(site, params, idx, prev_fields)
        except Exception:
            failed.append(idx + 1)
            continue
        prev_fields = wf.hidden_fields(page) or prev_fields
        all_rows.extend(got)
        seen.update(r.get(site.key_field) for r in got if r.get(site.key_field))

    # 失败页再用最后一次有效 VIEWSTATE 补一轮。
    if failed and prev_fields:
        still = []
        for page_no in failed:
            time.sleep(PAGE_PAUSE)
            try:
                page, got = _fetch_indexed(site, params, page_no - 1, prev_fields)
            except Exception:
                still.append(page_no)
                continue
            prev_fields = wf.hidden_fields(page) or prev_fields
            all_rows.extend(got)
            seen.update(r.get(site.key_field) for r in got if r.get(site.key_field))
        failed = still

    conn = wf.init_db(db_path)
    try:
        new, changed = wf.db_upsert(conn, site.name, all_rows, site, query=qkey)
        fetched = len(seen)
        complete = (
            not truncated
            and not failed
            and total is not None
            and fetched == total
            and fetched > 0
        )
        reason = ""
        if truncated:
            reason = f"超过 {MAX_PAGES} 页，只抓了前 {MAX_PAGES} 页"
        elif failed:
            reason = f"翻页失败：{failed}"
        elif total is None:
            reason = "页面上没有「共 N 条」，无法确认是否抓全"
        elif fetched != total:
            reason = f"入库 {fetched} 条，站点报 {total} 条"
        sold_marked = 0
        sold_skip = "结果不完整，跳过消失判定"
        if complete:
            allow, why = wf.disappearance_guard(
                conn, site.name, params,
                pages_known=True, failed_pages=[], all_rows=fetched,
                total=total, max_pages=0,
            )
            if allow:
                sold_marked = wf.mark_sold(conn, site.name, seen, wf.now_cn(), query=qkey)
                sold_skip = ""
            else:
                sold_skip = why
        note = json.dumps({
            "failed_pages": failed,
            "truncated": truncated,
            "partial_reason": reason,
            "sold_skip": sold_skip,
            "project_query": project_name,
        }, ensure_ascii=False)
        taken = wf.now_cn()
        conn.execute(
            "INSERT INTO snapshots (site,taken_at,query,total,new,changed,sold,alive,fetched,dtot,note)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (site.name, taken, qkey, fetched, new, changed, sold_marked,
             None, fetched, total or 0, note),
        )
        conn.commit()
    finally:
        conn.close()
    try:
        os.unlink(jar)
    except OSError:
        pass

    return {
        "ok": complete,
        "project_query": project_name,
        "district_code": district_code,
        "district": district_label(district_code),
        "usage": "住宅",
        "area_filter": None,
        "site_reported_available": total,
        "fetched_rows": len(seen),
        "failed_pages": failed,
        "truncated": truncated,
        "complete": complete,
        "partial_reason": reason or None,
        "sold_marked": sold_marked,
        "sold_skipped": sold_skip or None,
        "taken_at": taken,
        "new_rows": new,
        "changed_rows": changed,
    }


def _empty_coverage(project_name, district_code, reason) -> dict:
    return {
        "ok": False,
        "project_query": project_name,
        "district_code": district_code,
        "district": district_label(district_code),
        "usage": "住宅",
        "area_filter": None,
        "site_reported_available": 0,
        "fetched_rows": 0,
        "failed_pages": [],
        "truncated": False,
        "complete": False,
        "partial_reason": reason,
        "sold_marked": 0,
        "sold_skipped": reason,
        "taken_at": wf.now_cn(),
        "new_rows": 0,
        "changed_rows": 0,
    }


def discover(project_name: str, district: str | None = None) -> list[dict]:
    """只在工业园区探第一页。"""
    code = normalize_district(district)
    codes = [code]
    jar = tempfile.mktemp(prefix="wf_find_", suffix=".txt")
    site = load_site(jar)
    found = []
    try:
        for dist in codes:
            try:
                hit = probe_once(site, dist, project_name)
            except Exception as e:  # noqa: BLE001
                found.append({
                    "district_code": dist,
                    "district": district_label(dist),
                    "project_query": project_name,
                    "error": str(e),
                    "too_many": False,
                    "total": None,
                    "rows": [],
                    "pages": 0,
                })
                continue
            hit_public = {k: v for k, v in hit.items() if k not in ("page_html",)}
            found.append(hit_public)
    finally:
        try:
            os.unlink(jar)
        except OSError:
            pass
    return found
