#!/usr/bin/env python3
"""按项目名入库：用假页面，不访问住建局。"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.abspath(os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, SCRIPTS)

import live_lookup  # noqa: E402
import webforms_crawl as wf  # noqa: E402


def _row(shse_id, loc, area, price):
    return (
        f'<tr><td onclick="javascript:window.showModalDialog(&#39;SaleInfoHouseView.aspx?SHSE_ID={shse_id}&#39;, window, &#39;x&#39;);return false;">{loc}</td>'
        f'<td onclick="javascript:window.showModalDialog(&#39;ComPanyView.aspx?C_ID=1&#39;, window, &#39;x&#39;);return false;">测试开发公司</td>'
        f'<td>住宅</td><td>3室2厅2卫</td><td>{area}</td><td>{price}</td></tr>'
    )


def _page(rows_html, total, pages):
    return (
        '<html><body>'
        '<input type="hidden" name="__VIEWSTATE" value="abc" />'
        '<input type="hidden" name="__VIEWSTATEGENERATOR" value="gen" />'
        '<input type="hidden" name="__EVENTVALIDATION" value="ev" />'
        f'{rows_html}'
        f'<td>共 {total} 条 共 {pages} 页</td>'
        '</body></html>'
    )


class LiveLookupTest(unittest.TestCase):
    def setUp(self):
        self._pause = live_lookup.PAGE_PAUSE
        live_lookup.PAGE_PAUSE = 0
        self.db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db.close()

    def tearDown(self):
        live_lookup.PAGE_PAUSE = self._pause
        try:
            os.unlink(self.db.name)
        except OSError:
            pass

    def test_complete_crawl_then_marks_sold_on_the_next_one(self):
        first = _page(
            _row("1.1.101_MD001", "彩云里路501号平江观棠雅苑1幢101室", "120.5", "40000")
            + _row("1.1.102_MD001", "彩云里路501号平江观棠雅苑1幢102室", "120.5", "41000"),
            2, 1,
        )
        second = _page(
            _row("1.1.101_MD001", "彩云里路501号平江观棠雅苑1幢101室", "120.5", "40000"),
            1, 1,
        )
        calls = {"n": 0}

        def fake_probe(site, district, name):
            calls["n"] += 1
            html = first if calls["n"] == 1 else second
            return {
                "district_code": district,
                "district": "姑苏区",
                "project_query": name,
                "too_many": False,
                "total": 2 if calls["n"] == 1 else 1,
                "rows": site.parse_rows(html),
                "pages": 1,
                "page_html": html,
                "fields": wf.hidden_fields(html),
            }

        original = live_lookup.probe_once
        live_lookup.probe_once = fake_probe
        try:
            first_report = live_lookup.crawl_project(self.db.name, "平江观棠雅苑", "RD002")
            self.assertTrue(first_report["complete"])
            self.assertEqual(first_report["fetched_rows"], 2)
            self.assertEqual(first_report["sold_marked"], 0)
            self.assertTrue(first_report["sold_skipped"])

            second_report = live_lookup.crawl_project(self.db.name, "平江观棠雅苑", "工业园区")
            self.assertTrue(second_report["complete"])
            self.assertEqual(second_report["sold_marked"], 1)
        finally:
            live_lookup.probe_once = original

        conn = wf.init_db(self.db.name)
        try:
            rows = {
                key: sold
                for key, sold in conn.execute("SELECT key_id, sold_at FROM listings")
            }
        finally:
            conn.close()
        self.assertIsNone(rows["1.1.101_MD001"])
        self.assertIsNotNone(rows["1.1.102_MD001"])

    def test_failed_page_does_not_mark_sold(self):
        page1 = _page(
            _row("9.2.201_MD001", "苏州吴中经济开发区郭巷街道尹山湖韵佳苑2幢201室", "99", "30000"),
            2, 2,
        )
        original_probe = live_lookup.probe_once
        original_fetch = live_lookup._fetch_indexed

        def fake_probe(site, district, name):
            return {
                "district_code": district,
                "project_query": name,
                "too_many": False,
                "total": 2,
                "rows": site.parse_rows(page1),
                "pages": 2,
                "fields": wf.hidden_fields(page1),
            }

        def fake_fetch(*_args, **_kwargs):
            raise RuntimeError("这一页超时")

        live_lookup.probe_once = fake_probe
        live_lookup._fetch_indexed = fake_fetch
        try:
            report = live_lookup.crawl_project(self.db.name, "尹山湖韵佳苑", "园区")
        finally:
            live_lookup.probe_once = original_probe
            live_lookup._fetch_indexed = original_fetch
        self.assertFalse(report["complete"])
        self.assertEqual(report["district"], "工业园区")
        self.assertIn(2, report["failed_pages"])
        self.assertEqual(report["sold_marked"], 0)
        self.assertTrue(report["partial_reason"])


if __name__ == "__main__":
    unittest.main()
