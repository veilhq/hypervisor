"""Roadmap progress rollup: lane totals and milestone plan progress from a fixed payload."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from roadmap_progress import rollup  # noqa: E402

ROADMAP = {
    "today": "2026-12-16",
    "lanes": [
        {"id": "sso", "features": [7377]},
        {"id": "accessibility-508", "features": [9000]},
        {"id": "competition", "features": []},
    ],
    "milestones": [
        {"id": "sso-1", "lane": "sso", "due": "2026-12-31"},
        {"id": "sso-2", "lane": "sso", "due": "2027-01-31"},
        {"id": "sso-x", "lane": "sso", "due": None},
        {"id": "508-1", "lane": "accessibility-508", "due": "2026-12-31"},
    ],
    "plan_stories": [
        {"id": "101", "ado_id": 101, "title": "Login", "lane": "sso",
         "sprint": "Sprint 24", "sprint_start": "2026-12-07", "sprint_end": "2026-12-18", "points": 5},
        {"id": "102", "ado_id": 102, "title": "Logout", "lane": "sso",
         "sprint": "Sprint 24", "sprint_start": "2026-12-07", "sprint_end": "2026-12-18", "points": 3},
        {"id": "103", "ado_id": 103, "title": "Removed one", "lane": "sso",
         "sprint": "Sprint 24", "sprint_start": "2026-12-07", "sprint_end": "2026-12-18", "points": 3},
        {"id": "104", "ado_id": 104, "title": "Roster", "lane": "sso",
         "sprint": "Sprint 26", "sprint_start": "2027-01-04", "sprint_end": "2027-01-15", "points": 5},
        {"id": "NEW-508-01", "ado_id": None, "title": "Audit", "lane": "accessibility-508",
         "sprint": "Sprint 24", "sprint_start": "2026-12-07", "sprint_end": "2026-12-18", "points": 3},
    ],
}

ITEMS = [
    {"id": 101, "title": "Login", "type": "User Story", "state": "Closed", "points": 5,
     "iteration": "Sprint 24", "parent": 7377, "url": "u/101"},
    {"id": 102, "title": "Logout", "type": "User Story", "state": "Active", "points": 3,
     "iteration": "Sprint 24", "parent": 7377, "url": "u/102"},
    {"id": 103, "title": "Removed one", "type": "User Story", "state": "Removed", "points": 3,
     "iteration": "Sprint 24", "parent": 7377, "url": "u/103"},
    {"id": 104, "title": "Roster", "type": "User Story", "state": "New", "points": 5,
     "iteration": "Sprint 26", "parent": None, "url": "u/104"},
    {"id": 200, "title": "Unplanned bug", "type": "Bug", "state": "Resolved", "points": None,
     "iteration": "Sprint 24", "parent": 7377, "url": "u/200"},
]


class RollupTest(unittest.TestCase):
    def setUp(self):
        self.result = rollup(ROADMAP, ITEMS, "2026-12-16")

    def test_lane_totals_exclude_removed(self):
        sso = self.result["lanes"]["sso"]
        self.assertEqual(sso["total_items"], 4)
        self.assertEqual(sso["done_items"], 2)
        self.assertEqual(sso["total_points"], 13)
        self.assertEqual(sso["done_points"], 5)
        self.assertEqual(sso["percent"], 50)
        ids = [i["id"] for i in self.result["items"]["sso"]]
        self.assertNotIn(103, ids)

    def test_feature_child_not_in_plan_is_counted(self):
        bug = [i for i in self.result["items"]["sso"] if i["id"] == 200][0]
        self.assertTrue(bug["done"])
        self.assertIsNone(bug["points"])
        self.assertTrue(bug["in_ado"])

    def test_plan_story_without_parent_maps_by_plan_lane(self):
        ids = [i["id"] for i in self.result["items"]["sso"]]
        self.assertIn(104, ids)

    def test_plan_story_missing_from_ado(self):
        lane = self.result["lanes"]["accessibility-508"]
        self.assertEqual(lane["total_items"], 1)
        self.assertEqual(lane["done_items"], 0)
        self.assertEqual(lane["percent"], 0)
        item = self.result["items"]["accessibility-508"][0]
        self.assertEqual(item["id"], "NEW-508-01")
        self.assertFalse(item["in_ado"])
        self.assertFalse(item["done"])

    def test_percent_counts_stories_not_points(self):
        roadmap = {"lanes": [{"id": "sso", "features": [7377]}], "milestones": [], "plan_stories": []}
        items = [
            {"id": 1, "state": "Done", "points": 1, "parent": 7377},
            {"id": 2, "state": "Active", "points": 8, "parent": 7377},
            {"id": 3, "state": "Active", "points": None, "parent": 7377},
        ]
        lane = rollup(roadmap, items)["lanes"]["sso"]
        self.assertEqual(lane["total_points"], 9)
        self.assertEqual(lane["percent"], 33)

    def test_lane_with_no_items_has_null_percent(self):
        lane = self.result["lanes"]["competition"]
        self.assertEqual(lane["total_items"], 0)
        self.assertIsNone(lane["percent"])
        self.assertEqual(self.result["items"]["competition"], [])

    def test_milestone_planned_progress_by_sprint_end(self):
        ms = self.result["milestones"]
        # Removed plan story drops out; Sprint 26 story is after the Dec due date.
        self.assertEqual(ms["sso-1"], {"planned_done": 1, "planned_total": 2, "percent": 50})
        self.assertEqual(ms["sso-2"], {"planned_done": 1, "planned_total": 3, "percent": 33})
        self.assertEqual(ms["508-1"], {"planned_done": 0, "planned_total": 1, "percent": 0})

    def test_milestone_with_story_list_counts_only_those_stories(self):
        roadmap = {
            "lanes": [{"id": "sso", "features": [7377]}],
            "milestones": [{"id": "sso-1", "lane": "sso", "due": "2026-11-30", "stories": [1, 2, 3, 9]}],
            "plan_stories": [],
        }
        items = [
            {"id": 1, "state": "Closed", "parent": 7377},
            {"id": 2, "state": "Review", "parent": 7377},
            {"id": 3, "state": "Removed", "parent": 7377},
            {"id": 4, "state": "Closed", "parent": 7377},
            {"id": 9, "state": "Closed", "parent": None},
        ]
        ms = rollup(roadmap, items, "2026-12-16")["milestones"]["sso-1"]
        # Removed drops out; the unlisted lane story does not count; a listed story outside the lane does.
        self.assertEqual(ms, {"planned_done": 2, "planned_total": 3, "percent": 67})

    def test_unscheduled_milestone_has_null_percent(self):
        self.assertEqual(self.result["milestones"]["sso-x"],
                         {"planned_done": 0, "planned_total": 0, "percent": None})

    def test_drift_flags_open_items_outside_planned_sprint(self):
        roadmap = {
            "lanes": [{"id": "sso", "features": [7377]}],
            "milestones": [],
            "plan_stories": [
                {"ado_id": 1, "lane": "sso", "sprint": "Sprint 26", "sprint_start": "2027-01-04", "sprint_end": "2027-01-15"},
                {"ado_id": 2, "lane": "sso", "sprint": "Sprint 26", "sprint_start": "2027-01-04", "sprint_end": "2027-01-15"},
                {"ado_id": 3, "lane": "sso", "sprint": "Sprint 26", "sprint_start": "2027-01-04", "sprint_end": "2027-01-15"},
                {"ado_id": 4, "lane": "sso", "sprint": "", "sprint_start": None, "sprint_end": None},
                {"ado_id": 5, "lane": "sso", "sprint": "", "sprint_start": None, "sprint_end": None},
            ],
        }
        dates = {"2027-01": ("2027-01-04", "2027-01-15"), "2027-04": ("2027-02-15", "2027-02-26"),
                 "2027-08": ("2027-04-12", "2027-04-23")}
        items = [
            {"id": 1, "state": "New", "iteration": "2027-01", "parent": 7377},
            {"id": 2, "state": "New", "iteration": "2027-04", "parent": 7377},
            {"id": 3, "state": "Closed", "iteration": "2027-04", "parent": 7377},
            {"id": 4, "state": "New", "iteration": "2027-01", "parent": 7377},
            {"id": 5, "state": "New", "iteration": "2027-08", "parent": 7377},
            {"id": 6, "state": "New", "iteration": "2027-04", "parent": 7377},
        ]
        rows = {i["id"]: i for i in rollup(roadmap, items, None, dates)["items"]["sso"]}
        # Matching sprint, closed items, unplanned items and later-stays-later do not drift.
        self.assertFalse(rows[1]["drift"])
        self.assertTrue(rows[2]["drift"])
        self.assertFalse(rows[3]["drift"])
        self.assertTrue(rows[4]["drift"])
        self.assertFalse(rows[5]["drift"])
        self.assertFalse(rows[6]["drift"])
        self.assertEqual(rows[2]["planned"], "Sprint 26")
        self.assertEqual(rows[4]["planned"], "April or later")
        self.assertEqual(rows[6]["planned"], "")

    def test_drift_is_off_without_iteration_dates(self):
        self.assertFalse(any(i.get("drift") for i in self.result["items"]["sso"]))

    def test_empty_inputs(self):
        result = rollup({}, [], None)
        self.assertEqual(result, {"lanes": {}, "milestones": {}, "items": {}})


if __name__ == "__main__":
    unittest.main()
