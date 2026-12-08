"""Tests for editing one vein stroke of an archived draft.

The museum workflow is: pick one side vein in a saved case, redraw just that
stroke, and submit a revision.  The original case, its sketch and every old
verdict (including the frozen vein evidence) must remain openable exactly as
before; the original case must point at the new draft and the edited location.
"""

import json
import sqlite3
from copy import deepcopy
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from leafprofile.catalog import Store
from leafprofile.desk import Desk, DeskError
from leafprofile.measure.sources import select_sketch
from leafprofile.samples import trials
from leafprofile.web import handler_for


def trial_sketch(key="needle"):
    return next(item["sketch"] for item in trials() if item["id"] == key)


def straighten(vein):
    """Move the far endpoint toward the base axis: a plausible corrected stroke."""
    points = [list(point) for point in vein["points"]]
    end = points[-1]
    if end[1] != 0:
        end[1] -= 4 if end[1] > 0 else -4
    return points


def evidence_strokes(verdict):
    return verdict["result"]["candidates"][0]["parts"]["veins"]["query"]["strokes"]


class VeinRevisionDeskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "leaf.sqlite3"
        self.desk = Desk(Store(self.path))
        self.case = self.desk.submit(trial_sketch("needle"), "馆里存稿 · 侧脉描歪")
        self.cid = self.case["id"]
        self.source = self.desk.load(self.cid)
        self.veins = self.source["sketch"]["veins"]
        self.branch_index = next(i for i, vein in enumerate(self.veins) if vein["kind"] == "branch")
        self.branch_ordinal = sum(1 for v in self.veins[:self.branch_index] if v["kind"] == "branch")
        self.old_points = deepcopy(self.veins[self.branch_index]["points"])
        self.new_points = straighten(self.veins[self.branch_index])

    def test_revision_is_a_new_linked_case_with_only_one_stroke_changed(self):
        result = self.desk.revise_vein(self.cid, {"vein_index": self.branch_index,
                                                   "points": self.new_points})
        new_id = result["id"]
        self.assertNotEqual(new_id, self.cid)
        self.assertEqual(result["source_id"], self.cid)
        self.assertEqual(result["revision_of"], self.cid)
        self.assertEqual(result["parent_id"], self.cid)
        change = result["change"]
        self.assertEqual(change["type"], "vein-edit")
        self.assertEqual(change["vein_index"], self.branch_index)
        self.assertEqual(change["index"], self.branch_index)
        self.assertEqual(change["branch_index"], self.branch_ordinal)
        self.assertEqual(change["vein_kind"], "branch")
        self.assertEqual(change["before"]["points"], self.old_points)

        revised = self.desk.load(new_id)
        source_sketch = self.source["sketch"]
        new_sketch = revised["sketch"]
        # 未选择的部分一律保持：外缘、基尖、脉笔数量与其余每一笔。
        self.assertEqual(new_sketch["outline"], source_sketch["outline"])
        self.assertEqual(new_sketch["base"], source_sketch["base"])
        self.assertEqual(new_sketch["tip"], source_sketch["tip"])
        self.assertEqual(len(new_sketch["veins"]), len(source_sketch["veins"]))
        for i, vein in enumerate(new_sketch["veins"]):
            if i == self.branch_index:
                continue
            self.assertEqual(vein, source_sketch["veins"][i], f"第 {i} 笔脉线被意外修改")
        target = new_sketch["veins"][self.branch_index]
        self.assertEqual(target["kind"], "branch")
        self.assertEqual(len(target["points"]), len(self.new_points))
        for got, wanted in zip(target["points"], self.new_points, strict=True):
            self.assertAlmostEqual(got[0], wanted[0], places=6)
            self.assertAlmostEqual(got[1], wanted[1], places=6)
        # 新稿已经带着“调整这一笔后”的新判读。
        self.assertEqual(len(revised["verdicts"]), 1)
        self.assertEqual(result["active_verdict"], revised["verdicts"][0]["id"])
        new_strokes = evidence_strokes(revised["verdicts"][0])
        self.assertIn([[float(x), float(y)] for x, y in self.new_points],
                      [[[float(x), float(y)] for x, y in stroke] for stroke in new_strokes])

    def test_original_case_and_old_verdict_remain_exactly_openable(self):
        old_verdict = self.source["verdicts"][0]
        old_evidence = deepcopy(evidence_strokes(old_verdict))
        self.desk.revise_vein(self.cid, {"vein_index": self.branch_index, "points": self.new_points})

        reopened = self.desk.load(self.cid)
        # 原案卷的描图与全部判读记录逐字不变。
        self.assertEqual(reopened["sketch"], self.source["sketch"])
        self.assertEqual(reopened["verdicts"], self.source["verdicts"])
        self.assertEqual(reopened["verdicts"][0]["id"], old_verdict["id"])
        # 旧判读冻结的脉图证据仍是修改前的那一笔。
        self.assertEqual(evidence_strokes(reopened["verdicts"][0]), old_evidence)
        frozen_target = old_evidence[self.branch_ordinal]
        self.assertEqual([[float(x), float(y)] for x, y in frozen_target],
                         [[float(x), float(y)] for x, y in self.old_points])
        # 原案卷能找到新稿和改的位置。
        self.assertEqual(len(reopened["revisions"]), 1)
        summary = reopened["revisions"][0]
        self.assertEqual(summary["id"], reopened["revisions"][0]["id"])
        self.assertTrue(summary["id"])
        self.assertEqual(summary["vein_index"], self.branch_index)
        self.assertEqual(summary["position"], self.branch_index)
        self.assertEqual(summary["branch_index"], self.branch_ordinal)
        self.assertEqual(summary["after"]["points"],
                         json.loads(json.dumps(self.new_points)))
        self.assertEqual(reopened["vein_revisions"], reopened["revisions"])

    def test_revision_survives_reopen_and_lists_as_case_source(self):
        result = self.desk.revise_vein(self.cid, {"vein_index": self.branch_index,
                                                   "points": self.new_points})
        fresh = Desk(Store(self.path))
        original = fresh.load(self.cid)
        self.assertEqual([r["id"] for r in original["revisions"]], [result["id"]])
        revised = fresh.load(result["id"])
        self.assertEqual(revised["source_id"], self.cid)
        self.assertEqual(revised["change"]["vein_index"], self.branch_index)
        # 改笔新稿也能作为测量台等模块的描图来源。
        picked = select_sketch(fresh.store, "case", result["id"])
        self.assertEqual(picked["sketch"]["veins"][self.branch_index]["points"][-1][1],
                         revised["sketch"]["veins"][self.branch_index]["points"][-1][1])
        listed = [item for item in fresh.store.cases() if item["id"] == result["id"]]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["source_id"], self.cid)

    def test_three_argument_and_branch_ordinal_call_styles(self):
        # (case_id, vein_index, points) 直接调用形式，raw index 1 是第一笔侧脉。
        result = self.desk.revise_vein(self.cid, self.branch_index, self.new_points)
        self.assertEqual(result["change"]["vein_index"], self.branch_index)
        # branch_index 只数侧脉：第 0 条侧脉同样落到 veins[1]。
        second = straighten(self.veins[2])
        result2 = self.desk.revise_vein(self.cid, branch_index=0, points=second)
        self.assertEqual(result2["change"]["vein_index"], 1)
        self.assertEqual(result2["change"]["branch_index"], 0)
        # 原案卷现在有两条修订稿。
        self.assertEqual(len(self.desk.load(self.cid)["revisions"]), 2)

    def test_full_sketch_submission_is_diffed_and_limited_to_one_vein(self):
        edited = deepcopy(self.source["sketch"])
        edited["veins"][self.branch_index]["points"] = self.new_points
        result = self.desk.revise_vein(self.cid, {"sketch": edited})
        self.assertEqual(result["change"]["vein_index"], self.branch_index)

        two_changes = deepcopy(self.source["sketch"])
        two_changes["veins"][self.branch_index]["points"] = self.new_points
        two_changes["veins"][2]["points"] = straighten(self.veins[2])
        with self.assertRaises(DeskError) as caught:
            self.desk.revise_vein(self.cid, {"sketch": two_changes})
        self.assertEqual(caught.exception.status, 400)

        moved_outline = deepcopy(self.source["sketch"])
        moved_outline["outline"][10] = [moved_outline["outline"][10][0] + 3,
                                       moved_outline["outline"][10][1] + 3]
        with self.assertRaises(DeskError):
            self.desk.revise_vein(self.cid, {"sketch": moved_outline})

        no_change = deepcopy(self.source["sketch"])
        with self.assertRaises(DeskError):
            self.desk.revise_vein(self.cid, {"sketch": no_change})
        # 只有第一次成功的全草图修订落库；被拒绝的提交没有产生新案卷。
        self.assertEqual(len(self.desk.load(self.cid)["revisions"]), 1)

    def test_invalid_location_and_points_are_rejected_without_writing(self):
        with self.assertRaises(DeskError) as caught:
            self.desk.revise_vein(self.cid, {"vein_index": 99, "points": self.new_points})
        self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(DeskError):
            self.desk.revise_vein(self.cid, {"vein_index": -1, "points": self.new_points})
        with self.assertRaises(DeskError) as caught:
            self.desk.revise_vein(self.cid, {"vein_index": self.branch_index, "points": [[0, 0]]})
        self.assertEqual(caught.exception.status, 422)
        outside = [[84, 0], [98.4, 400]]  # 远在叶片轮廓之外
        with self.assertRaises(DeskError) as caught:
            self.desk.revise_vein(self.cid, {"vein_index": self.branch_index, "points": outside})
        self.assertEqual(caught.exception.status, 422)
        with self.assertRaises(DeskError):
            self.desk.revise_vein("a" * 32, {"vein_index": 0, "points": self.new_points})
        self.assertEqual(len(self.desk.store.cases()), 1)

    def test_baseline_database_without_revision_columns_is_migrated(self):
        legacy = self.path
        legacy.unlink()
        raw = sqlite3.connect(legacy)
        raw.executescript("""
            CREATE TABLE cases (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, sketch TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE refs (
                id TEXT PRIMARY KEY, taxon TEXT NOT NULL, title TEXT NOT NULL,
                sketch TEXT NOT NULL, case_id TEXT UNIQUE REFERENCES cases(id)
            );
            CREATE TABLE verdicts (
                id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
                created_at TEXT NOT NULL, result TEXT NOT NULL, reference_ids TEXT NOT NULL
            );
        """)
        raw.execute("INSERT INTO cases VALUES (?, ?, ?, ?)",
                    ("b" * 32, "旧库存稿", json.dumps(trial_sketch("needle")), "2026-01-01T00:00:00+00:00"))
        raw.commit()
        raw.close()

        store = Store(legacy)  # 触发迁移与参照录入
        case = Desk(store).load("b" * 32)
        self.assertIsNone(case["source_id"])
        self.assertEqual(case["revisions"], [])
        result = Desk(store).revise_vein("b" * 32, {"vein_index": 1, "points": self.new_points})
        self.assertEqual(result["source_id"], "b" * 32)
        self.assertEqual(len(Desk(Store(legacy)).load("b" * 32)["revisions"]), 1)


class VeinRevisionHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.desk = Desk(Store(Path(self.temp.name) / "http.sqlite3"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.desk))
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.sketch = trial_sketch("frost")  # 10 笔侧脉
        with self.request("/api/cases", {"sketch": self.sketch, "title": "HTTP 改笔案卷"}) as response:
            self.assertEqual(response.status, 201)
            self.case = json.load(response)
        self.cid = self.case["id"]
        self.source = self.desk.load(self.cid)

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def request(self, path, data=None, method=None):
        payload = None if data is None else json.dumps(data).encode()
        headers = {} if data is None else {"Content-Type": "application/json"}
        return urlopen(Request(self.origin + path, data=payload, headers=headers, method=method), timeout=5)

    def new_points_for(self, raw_index):
        return straighten(self.source["sketch"]["veins"][raw_index])

    def test_revise_route_response_linkage_and_original_index(self):
        target = 1  # 第一笔侧脉（veins[0] 是中脉）
        body = {"vein_index": target, "points": self.new_points_for(target)}
        with self.request(f"/api/cases/{self.cid}/revise", body) as response:
            self.assertEqual(response.status, 201)
            created = json.load(response)
        self.assertEqual(created["id"] != self.cid, True)
        self.assertEqual(created["source_id"], self.cid)
        # 兼容信封式响应。
        self.assertEqual(created["case"]["id"], created["id"])
        self.assertEqual(created["change"]["vein_index"], target)

        with self.request(f"/api/cases/{self.cid}") as response:
            original = json.load(response)
        self.assertEqual(original["sketch"], self.source["sketch"])
        self.assertEqual(len(original["revisions"]), 1)
        self.assertEqual(original["revisions"][0]["id"], created["id"])
        self.assertEqual(original["revisions"][0]["vein_index"], target)

        with self.request(f"/api/cases/{self.cid}/revisions") as response:
            listing = json.load(response)
        self.assertEqual([r["id"] for r in listing["revisions"]], [created["id"]])

        with self.request(f"/api/cases/{created['id']}") as response:
            revised = json.load(response)
        self.assertEqual(revised["sketch"]["outline"], self.source["sketch"]["outline"])
        self.assertEqual(revised["sketch"]["veins"][target]["points"],
                         created["change"]["after"]["points"])

    def test_alias_routes_and_restful_vein_path_all_create_revisions(self):
        # /api/revisions 集合端点，使用 camelCase 字段别名。
        with self.request("/api/revisions", {
                "case_id": self.cid, "veinIndex": 2, "newPoints": self.new_points_for(2)}) as response:
            self.assertEqual(response.status, 201)
            first = json.load(response)
        self.assertEqual(first["change"]["vein_index"], 2)

        # REST 风格 /api/cases/<id>/veins/<index>
        with self.request(f"/api/cases/{self.cid}/veins/3",
                          {"points": self.new_points_for(3)}) as response:
            self.assertEqual(response.status, 201)
            second = json.load(response)
        self.assertEqual(second["change"]["vein_index"], 3)

        # 动作别名 vein-edit
        with self.request(f"/api/cases/{self.cid}/vein-edit",
                          {"vein_index": 4, "points": self.new_points_for(4)}) as response:
            self.assertEqual(response.status, 201)
            third = json.load(response)
        self.assertEqual(third["change"]["vein_index"], 4)

        with self.request(f"/api/cases/{self.cid}/amendments") as response:
            listing = json.load(response)
        self.assertEqual(len(listing["amendments"]), 3)

        with self.request(f"/api/cases/{self.cid}/veins") as response:
            veins = json.load(response)["veins"]
        self.assertEqual([v["index"] for v in veins], list(range(len(veins))))

    def test_invalid_revision_returns_400_and_creates_nothing(self):
        with self.assertRaises(HTTPError) as caught:
            self.request(f"/api/cases/{self.cid}/revise",
                        {"vein_index": 999, "points": self.new_points_for(1)})
        self.assertEqual(caught.exception.code, 400)
        error = json.load(caught.exception)
        self.assertIn("脉线序号", error["error"])
        with self.request(f"/api/cases/{self.cid}") as response:
            original = json.load(response)
        self.assertEqual(original["revisions"], [])
        self.assertEqual(original["verdicts"], self.source["verdicts"])

    def test_desk_ui_assets_expose_revision_flow(self):
        with self.request("/") as response:
            html = response.read().decode("utf-8")
        for marker in ("start-vein-edit", "vein-edit-bar", "vein-pick", "vein-submit",
                       "revision-panel", "revision-list", "open-source-case"):
            self.assertIn(marker, html)
        with self.request("/desk.js") as response:
            js = response.read().decode("utf-8")
        for marker in ("startVeinEdit", "submitVeinRevision", "/revise", "handleVeinClick",
                       "revision-list"):
            self.assertIn(marker, js)
        with self.request("/desk.css") as response:
            css = response.read().decode("utf-8")
        self.assertIn(".vein-edit", css)
        self.assertIn(".revision-item", css)


if __name__ == "__main__":
    unittest.main()
