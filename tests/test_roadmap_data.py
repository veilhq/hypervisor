"""Roadmap data parser: phases, milestones, plan join, plan stories, sprints, gates."""
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from site_utils import roadmap_data  # noqa: E402
from site_utils.roadmap_data import build_roadmap_data, parse_phase_range  # noqa: E402

ROADMAP = """# Platform 2 Roadmap

## Decisions and Gates

| Item | Blocks | Planning status | Our status | Evidence |
|---|---|---|---|---|
| SSO Q7: provider registrations | `add-google` | Open | **Decided in the build.** | [4] |
| SSO Q11: issuer address | `oidc-provider-core` (8406) | Open | Open; now the only gate | [1] |
| Google brand verification | Google in prod | Start later | Not started | [4] |
| Vendor contract signed | Website build | Open | Open | [2] |

## Milestones

| Milestone | Kyle's plan | Target | Plan status |
|---|---|---|---|
| Old table | Dec 2026 | Dec 18, 2026 | On track |

## FY27 Roadmap (2026-12-11)

### Phases

| Capability | Plan | Development | Testing | Maintain / Sustain | ADO Feature |
|---|---|---|---|---|---|
| SSO for educators and students | Oct 2026 | Nov 2026-Feb 2027 | Mar-Apr 2027 | May 2027 on | 7377 |
| Ordering and fulfillment | Oct-Nov 2026 | Dec 2026-Mar 2027 | - | Aug 2027 on | 7476 |
| 508 Compliance | Oct 2026 | Nov 2026-Jul 2027 | - | Aug 2027 on | 7790 |
| Reporting Platformwide | Oct 2026 | Nov 2026-Jan 2028 | - | - | - |

### Milestones

| Capability | Milestone | Target | Type | Billable | Plan milestone | Owner | Status | Stories |
|---|---|---|---|---|---|---|---|---|
| SSO for educators and students | Google and Microsoft (non student) Complete | Dec 2026 | Internal | Yes | Google sign-in for educators; Microsoft sign-in for educators | | | 8019, 8440 |
| SSO for educators and students | Student sign-in for classrooms | Aug 2027 | Internal | Yes | Student sign-in for classrooms | | |
| SSO for educators and students | Clever rostering and sign-in | To be scheduled | Internal | Yes | | | |
| Ordering and fulfillment | API Build Complete | Jan 2027 | Both | No | Ordering API build complete | | |
| Reporting Platformwide | Program Impact Reporting | Jan 2028 | External | Yes | | Vendor | Done |
"""

STORY_PLAN = """# Roadmap Story Plan

## Feature targets

### SSO, Identity Provider & Integration

| Milestone | Kyle's plan | Target | Status |
| --- | --- | --- | --- |
| Google sign-in for educators | Dec 2026 | **Dec 18, 2026** | On track |
| Microsoft sign-in for educators | Dec 2026 | **Jan 15, 2027** | Slips |
| Student sign-in for classrooms | Aug 2027 | **Start Apr 2027** | On track |

| # | ID | Story | Suggested sprint | Pts |
| --- | --- | --- | --- | --- |
| 1 | 8403 | Educator Sign-In: Google Sign-In | S24 - Dec 7-18 | 8 |
| 2 | 8418 | Educator Sign-In: Provider Registration | S24 - Dec 7-18 | - |
| 3 | 8407 | Educator Sign-In: Microsoft Sign-In | S25 - Dec 21-Jan 1 | - |

### Ordering and Fulfillment Services

| Milestone | Kyle's plan | Target | Status |
| --- | --- | --- | --- |
| Ordering API build complete | Jan 2027 | **Jan 29, 2027** | On track |

| # | ID | Story | Suggested sprint | Pts |
| --- | --- | --- | --- | --- |
| 1 | 8500 | Ordering: Catalog API | S25 - Dec 21-Jan 1 | 5 |

### 508 Compliance

| # | ID | Story | Suggested sprint | Pts |
| --- | --- | --- | --- | --- |
| 1 | NEW-508-01 | Interim CAPTCHA fix | S24 - Dec 7-18 | 1 |

## Stories by sprint

### Sprint 24 (2026-12-07 to 2026-12-18)

| ID | Story | Feature | State | Pts | Why this sprint |
| --- | --- | --- | --- | --- | --- |
| 8403 | Educator Sign-In: Google Sign-In | SSO | In Progress | 8 | Finish |
| 8650 | AWS Sanitation: Upgrade portal-db | Security | Review | 5 | Finish |
| NEW-508-01 | Interim CAPTCHA fix | 508 | To create | 1 | Quick wins |

### Sprint 25 (2026-12-21 to 2027-01-01)

| ID | Story | Feature | State | Pts | Why this sprint |
| --- | --- | --- | --- | --- | --- |
| 8407 | Educator Sign-In: Microsoft Sign-In | SSO | Refining | - | Dec milestone |
"""

NEEDED_BY_PRD = """# PRD: Single Sign-On

## 12. Open questions

| # | Question | Needed by |
|---|---|---|
| Q1 | Should Microsoft sign-in accept **personal accounts**? | Phase 0 |
| Q3 | ~~What is the minimum Clever rostering?~~ **Moved** elsewhere. | - |
| Q4 | Who owns the database? Resolved 2026-11-24: ops. | Phase 1 |
| Q11 | What is the permanent issuer URL? | Phase 0 |
"""

STATUS_PRD = """# CMS PRD

## 12. Open Questions

| # | Question | Owner | Status |
|---|----------|-------|--------|
| 1 | CMS frontend: separate app? | Dev | Decided |
| 3 | Subscription model: group vs. individual tiers? | Biz | **Need input** |
| 4 | PPT delivery: file download or viewer? | Dev | TBD |
"""


def _write(root, rel, text):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class PhaseRangeTest(unittest.TestCase):
    def test_single_month(self):
        self.assertEqual(parse_phase_range("Oct 2026"), (date(2026, 10, 1), date(2026, 10, 31), False))

    def test_range_in_one_year(self):
        self.assertEqual(parse_phase_range("Mar-Apr 2027"), (date(2027, 3, 1), date(2027, 4, 30), False))

    def test_range_across_years(self):
        self.assertEqual(parse_phase_range("Dec 2026-May 2027"), (date(2026, 12, 1), date(2027, 5, 31), False))

    def test_range_wrapping_year_without_start_year(self):
        self.assertEqual(parse_phase_range("Nov-Jan 2027"), (date(2026, 11, 1), date(2027, 1, 31), False))

    def test_open_ended(self):
        self.assertEqual(parse_phase_range("Aug 2027 on"), (date(2027, 8, 1), None, True))

    def test_dash_and_blank(self):
        self.assertIsNone(parse_phase_range("-"))
        self.assertIsNone(parse_phase_range(""))


class BuildRoadmapDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.tmp.name
        _write(root, roadmap_data.ROADMAP_DOC, ROADMAP)
        _write(root, roadmap_data.STORY_PLAN_DOC, STORY_PLAN)
        _write(root, roadmap_data.PRD_SOURCES[0][0], NEEDED_BY_PRD)
        _write(root, "context/cms/cms-prd.md", STATUS_PRD)
        cls.data = build_roadmap_data(root, today=date(2026, 12, 16))
        cls.milestones = {m["name"]: m for m in cls.data["milestones"]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_top_level_shape(self):
        self.assertEqual(self.data["today"], "2026-12-16")
        self.assertEqual(self.data["phase_kinds"], ["plan", "development", "testing", "maintain"])
        self.assertEqual(self.data["domain"], {"start": "2026-10-01", "end": "2028-01-31"})
        json.dumps(self.data, ensure_ascii=True)

    def test_lanes_in_table_order_with_features(self):
        lanes = self.data["lanes"]
        self.assertEqual([lane["id"] for lane in lanes], ["sso", "ordering", "accessibility-508", "reporting"])
        self.assertEqual(lanes[0]["features"], [7377])
        self.assertEqual(lanes[3]["features"], [])
        self.assertEqual(lanes[0]["source"], {"doc": roadmap_data.ROADMAP_DOC, "heading": "FY27 Roadmap (2026-12-11)"})

    def test_phase_spans_skip_dash_and_extend_open_end(self):
        ordering = self.data["lanes"][1]
        self.assertEqual([p["kind"] for p in ordering["phases"]], ["plan", "development", "maintain"])
        self.assertEqual(ordering["phases"][-1], {"kind": "maintain", "start": "2027-08-01", "end": "2028-01-31"})
        reporting = self.data["lanes"][3]
        self.assertEqual(reporting["phases"][1]["end"], "2028-01-31")

    def test_scheduled_milestone(self):
        api = self.milestones["API Build Complete"]
        self.assertEqual(api["id"], "ordering-1")
        self.assertEqual(api["target_month"], "2027-01")
        self.assertEqual(api["due"], "2027-01-31")
        self.assertEqual(api["type"], "both")
        self.assertFalse(api["billable"])
        self.assertFalse(api["unscheduled"])

    def test_to_be_scheduled_milestone(self):
        clever = self.milestones["Clever rostering and sign-in"]
        self.assertTrue(clever["unscheduled"])
        self.assertIsNone(clever["target_month"])
        self.assertIsNone(clever["due"])
        self.assertEqual(clever["id"], "sso-3")

    def test_owner_and_status_columns(self):
        report = self.milestones["Program Impact Reporting"]
        self.assertTrue(report["vendor"])
        self.assertTrue(report["done"])
        api = self.milestones["API Build Complete"]
        self.assertFalse(api["vendor"])
        self.assertFalse(api["done"])

    def test_stories_column(self):
        google = self.milestones["Google and Microsoft (non student) Complete"]
        self.assertEqual(google["stories"], [8019, 8440])
        self.assertEqual(self.milestones["API Build Complete"]["stories"], [])

    def test_blank_plan_milestone_has_no_plan(self):
        self.assertIsNone(self.milestones["Program Impact Reporting"]["plan"])

    def test_multi_name_plan_join_takes_latest_date_and_worst_status(self):
        plan = self.milestones["Google and Microsoft (non student) Complete"]["plan"]
        self.assertEqual(plan["names"], ["Google sign-in for educators", "Microsoft sign-in for educators"])
        self.assertEqual(plan["target"], "2027-01-15")
        self.assertEqual(plan["status"], "Slips")

    def test_start_month_plan_target_has_no_date(self):
        plan = self.milestones["Student sign-in for classrooms"]["plan"]
        self.assertIsNone(plan["target"])
        self.assertEqual(plan["status"], "On track")

    def test_sprints_from_headings(self):
        self.assertEqual(self.data["sprints"], [
            {"name": "Sprint 24", "start": "2026-12-07", "end": "2026-12-18"},
            {"name": "Sprint 25", "start": "2026-12-21", "end": "2027-01-01"},
        ])

    def test_sprint_block_heading_and_cell(self):
        text = "### Sprint 30-31 (2027-03-01 to 2027-03-26)\n"
        self.assertEqual(roadmap_data.parse_sprints(text),
                         [{"name": "Sprint 30-31", "start": "2027-03-01", "end": "2027-03-26"}])
        self.assertEqual(roadmap_data._sprint_name("S30-31 - Mar 1-26"), "Sprint 30-31")
        self.assertEqual(roadmap_data._sprint_name("April or later"), "")

    def test_plan_stories_from_feature_and_sprint_tables(self):
        stories = {s["id"]: s for s in self.data["plan_stories"]}
        self.assertEqual(set(stories), {"8403", "8418", "8407", "8500", "NEW-508-01", "8650"})
        google = stories["8403"]
        self.assertEqual((google["ado_id"], google["lane"], google["sprint"], google["points"]), (8403, "sso", "Sprint 24", 8))
        self.assertEqual((google["sprint_start"], google["sprint_end"]), ("2026-12-07", "2026-12-18"))
        self.assertIsNone(stories["8418"]["points"])
        self.assertEqual(stories["8500"]["lane"], "ordering")
        self.assertEqual(stories["8650"]["lane"], "security")
        self.assertEqual(stories["8650"]["sprint"], "Sprint 24")

    def test_new_story_ids_have_no_ado_id(self):
        story = next(s for s in self.data["plan_stories"] if s["id"] == "NEW-508-01")
        self.assertIsNone(story["ado_id"])
        self.assertEqual(story["lane"], "accessibility-508")

    def test_roadmap_gates_keep_open_rows_only(self):
        gates = [g for g in self.data["gates"] if g["group"] == "Roadmap"]
        self.assertEqual([g["id"] for g in gates], ["SSO Q11", "Gate 4"])
        self.assertEqual(gates[0]["text"], "issuer address")
        self.assertEqual(gates[0]["blocks"], "oidc-provider-core (8406)")
        self.assertEqual(gates[1]["text"], "Vendor contract signed")

    def test_needed_by_prd_drops_struck_and_resolved(self):
        gates = [g for g in self.data["gates"] if g["group"] == "PRD: Single Sign-On"]
        self.assertEqual([g["id"] for g in gates], ["SSO Q1", "SSO Q11"])
        self.assertEqual(gates[0]["needed_by"], "Phase 0")
        self.assertEqual(gates[0]["text"], "Should Microsoft sign-in accept personal accounts?")
        self.assertEqual(gates[0]["source"]["heading"], "12. Open questions")

    def test_status_prd_drops_decided_and_keeps_owner(self):
        gates = [g for g in self.data["gates"] if g["group"] == "CMS PRD"]
        self.assertEqual([g["id"] for g in gates], ["CMS Q3", "CMS Q4"])
        self.assertEqual(gates[0]["owner"], "Biz")
        self.assertEqual(gates[0]["needed_by"], "")

    def test_missing_prds_are_reported(self):
        missing = [e for e in self.data["errors"] if e.startswith("Missing source doc")]
        self.assertEqual(len(missing), 3)


class MissingDocsTest(unittest.TestCase):
    def test_empty_root_returns_errors_and_empty_collections(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = build_roadmap_data(tmp, today=date(2026, 12, 16))
        for key in ("lanes", "milestones", "plan_stories", "sprints", "gates"):
            self.assertEqual(data[key], [])
        self.assertEqual(data["domain"], {"start": None, "end": None})
        self.assertEqual(len(data["errors"]), 2 + len(roadmap_data.PRD_SOURCES))

    def test_doc_without_tables_reports_missing_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write(tmp, roadmap_data.ROADMAP_DOC, "# Roadmap\n\nNo tables here.\n")
            data = build_roadmap_data(tmp)
        self.assertTrue(any("No FY27 Phases table" in e for e in data["errors"]))
        self.assertTrue(any("No FY27 Milestones table" in e for e in data["errors"]))
        self.assertEqual(data["lanes"], [])


if __name__ == "__main__":
    unittest.main()
