#!/usr/bin/env python3
"""楼盘查询：对着仓库里的真实 housing.db，不启动 MCP。"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.abspath(os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, SCRIPTS)

import housing_query  # noqa: E402


class HousingQueryTest(unittest.TestCase):
    def setUp(self):
        self.conn = housing_query.connect()

    def tearDown(self):
        self.conn.close()

    def test_default_project_is_tianyi(self):
        summary = housing_query.sales_summary(self.conn, "")
        self.assertEqual(summary["project"], "天熠星湖雅苑")
        self.assertIn("天熠", summary["display"])
        self.assertEqual(summary["available"] + summary["sold"], summary["units_tracked"])
        self.assertGreater(summary["units_tracked"], 0)
        self.assertGreater(summary["available"], 0)
        self.assertIsNone(summary["wangqian_count"])
        self.assertIsNone(summary["rengou_count"])
        self.assertIn("已售", summary["caveat"])
        tracked = self.conn.execute(
            "SELECT COUNT(*) FROM listings WHERE location LIKE '%天熠星湖雅苑%'"
        ).fetchone()[0]
        self.assertEqual(summary["units_tracked"], tracked)

    def test_aliases_resolve_to_same_project(self):
        for name in ("天熠东方", "象屿天熠东方", "天熠星湖雅苑", "天熠"):
            summary = housing_query.sales_summary(self.conn, name)
            self.assertEqual(summary["project"], "天熠星湖雅苑", name)

    def test_other_project_by_display_name(self):
        summary = housing_query.sales_summary(self.conn, "保利珺华赋")
        self.assertEqual(summary["project"], "君华雅筑")
        self.assertEqual(summary["display"], "保利珺华赋")

    def test_building_units_sum_to_project(self):
        detail = housing_query.building_breakdown(self.conn, "天熠东方", include_units=True)
        self.assertGreaterEqual(len(detail["buildings"]), 1)
        self.assertEqual(sum(b["total"] for b in detail["buildings"]), detail["units_tracked"])
        for building in detail["buildings"]:
            self.assertEqual(building["available"] + building["sold"], building["total"])
            self.assertEqual(len(building["units"]), building["total"])
            for unit in building["units"]:
                self.assertIn(unit["status"], ("可售", "已售"))
                self.assertTrue(unit["location"])

    def test_building_counts_without_units(self):
        detail = housing_query.building_breakdown(self.conn, "天熠东方", include_units=False)
        self.assertNotIn("units", detail["buildings"][0])
        self.assertGreater(detail["buildings"][0]["total"], 0)

    def test_history_compares_latest_two_snapshots(self):
        history = housing_query.sales_history(self.conn, "天熠东方", "", "")
        pair = history["latest_vs_previous"]
        self.assertIsNotNone(pair)
        self.assertTrue(pair["latest"]["taken_at"])
        self.assertTrue(pair["previous"]["taken_at"])
        self.assertLess(pair["previous"]["taken_at"][:10], pair["latest"]["taken_at"][:10])
        self.assertEqual(
            pair["available_delta"],
            pair["latest"]["available"] - pair["previous"]["available"],
        )
        self.assertTrue(history["daily"])
        self.assertGreaterEqual(history["snapshot_count"], 2)

    def test_history_date_window_is_honored(self):
        history = housing_query.sales_history(self.conn, "天熠东方", "2026-11-01", "2026-11-30")
        self.assertEqual(history["date_from"], "2026-11-01")
        self.assertEqual(history["date_to"], "2026-11-30")
        for point in history["daily"]:
            self.assertTrue("2026-11-01" <= point["date"] <= "2026-11-30")
        for unit in history["sold_in_range"]:
            self.assertTrue("2026-11-01" <= unit["sold_at"][:10] <= "2026-11-30")

    def test_unknown_and_ambiguous_names(self):
        with self.assertRaises(housing_query.QueryError):
            housing_query.sales_summary(self.conn, "完全不存在的楼盘ZZZ")
        with self.assertRaises(housing_query.QueryError) as caught:
            housing_query.sales_summary(self.conn, "雅")
        self.assertIn("多个楼盘", str(caught.exception))

    def test_bad_date_rejected(self):
        with self.assertRaises(housing_query.QueryError):
            housing_query.sales_history(self.conn, "天熠东方", "11/01", "")
        with self.assertRaises(housing_query.QueryError):
            housing_query.sales_history(self.conn, "天熠东方", "2026-12-01", "2026-11-01")

    def test_list_projects_marks_default(self):
        listed = housing_query.list_projects(self.conn)
        defaults = [p for p in listed["projects"] if p["is_default"]]
        self.assertEqual(len(defaults), 1)
        self.assertEqual(defaults[0]["project"], "天熠星湖雅苑")
        self.assertGreater(listed["count"], 1)


if __name__ == "__main__":
    unittest.main()
