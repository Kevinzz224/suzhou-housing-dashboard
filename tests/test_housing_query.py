#!/usr/bin/env python3
"""楼盘查询：对着仓库里的真实 housing.db，不访问住建局。"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.abspath(os.path.join(HERE, "..", "scripts"))
sys.path.insert(0, SCRIPTS)

import housing_query  # noqa: E402


class HousingQueryTest(unittest.TestCase):
    def test_project_argument_is_required(self):
        body = housing_query.sales_summary("")
        self.assertTrue(body.get("need_project"))
        listed = housing_query.search_projects("")
        self.assertTrue(listed.get("need_project"))

    def test_alias_and_display_name_resolve_without_default(self):
        for name in ("天熠东方", "象屿天熠东方", "天熠星湖雅苑", "天熠"):
            summary = housing_query.sales_summary(name)
            self.assertEqual(summary["project"], "天熠星湖雅苑", name)
            self.assertEqual(summary["district"], "工业园区")
            self.assertIn("天熠", summary["display"])
            self.assertTrue(summary["address"])
            self.assertTrue(summary["company"])
            self.assertEqual(summary["available"] + summary["sold"], summary["units_tracked"])
            self.assertGreater(summary["units_tracked"], 0)
            self.assertFalse(summary["coverage"]["complete"])
            self.assertTrue(summary["coverage"]["partial_reason"])

    def test_other_project_by_marketing_name(self):
        summary = housing_query.sales_summary("保利珺华赋")
        self.assertEqual(summary["project"], "君华雅筑")
        self.assertEqual(summary["display"], "保利珺华赋")
        self.assertEqual(summary["district"], "工业园区")

    def test_ambiguous_name_returns_candidates(self):
        body = housing_query.sales_summary("雅")
        self.assertTrue(body.get("need_disambiguation"))
        self.assertGreater(body["candidate_count"], 1)
        sample = body["candidates"][0]
        for key in ("project", "display", "district", "address", "company"):
            self.assertIn(key, sample)
            self.assertTrue(sample[key], key)

    def test_only_industrial_park(self):
        park = housing_query.list_projects()
        self.assertGreater(park["count"], 0)
        self.assertEqual(park["district"], "工业园区")
        self.assertTrue(all(item["district"] == "工业园区" for item in park["projects"]))
        self.assertIn("天熠星湖雅苑", {item["project"] for item in park["projects"]})
        with self.assertRaises(housing_query.QueryError):
            housing_query.list_projects("吴中区")

    def test_unknown_project_stays_on_the_local_database(self):
        body = housing_query.sales_summary("完全不存在的楼盘ZZZ")
        self.assertTrue(body.get("not_found"))
        self.assertIn("不会访问住建局", body["message"])
        found = housing_query.search_projects("完全不存在的楼盘ZZZ")
        self.assertTrue(found.get("not_found"))
        self.assertIn("本地数据库", found["source"])

    def test_building_units_follow_the_named_project(self):
        detail = housing_query.building_breakdown("天熠东方", include_units=True)
        self.assertEqual(detail["project"], "天熠星湖雅苑")
        self.assertEqual(sum(item["total"] for item in detail["buildings"]), detail["units_tracked"])
        self.assertTrue(detail["buildings"][0]["units"])

    def test_history_compares_previous_calendar_day(self):
        history = housing_query.sales_history("天熠东方")
        pair = history["latest_vs_previous"]
        self.assertIsNotNone(pair)
        self.assertLess(pair["previous"]["taken_at"][:10], pair["latest"]["taken_at"][:10])
        self.assertEqual(
            pair["available_delta"],
            pair["latest"]["available"] - pair["previous"]["available"],
        )
        self.assertTrue(history["tracked_since"])

    def test_outside_the_park_is_rejected(self):
        with self.assertRaises(housing_query.QueryError):
            housing_query.list_projects("火星")


if __name__ == "__main__":
    unittest.main()
