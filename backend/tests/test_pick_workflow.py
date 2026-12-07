"""领件视图与领件流程验收测试。

覆盖任务叙事：
- 领件视图按适用机型排列，展示在库/预留/真正可领规格数量；
- 两只同型滚轮初始可领一只（老工单预留），迟到退订撤销预留后可领变两只；
- 同一维保计划只提交一次「按可供情况」申请，重发返回原数量与原凭据；
- 可先保一只再补领，或首次正式领件按实际可用量发齐；
- 同名不同规格分别确认数量，清单说明适用机型；
- 撤销未领取预留恢复数量；已领走部件须有退回记录才重新计入可领；
- 计划提交确认时核验领件凭据覆盖规格数量，缺件维持待确认，齐件才已确认；
- 开工登记与新模块通用资源接口、OpenAPI 契约。
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient


class _PickTestBase(unittest.TestCase):
    client: TestClient
    tmp_dir: str
    _old_db: str | None
    _old_env: str | None
    _original_path: Path

    @classmethod
    def _start_isolated_db(cls) -> None:
        cls.tmp_dir = tempfile.mkdtemp(prefix="pick-test-")
        db_path = Path(cls.tmp_dir) / "workbench.sqlite3"
        cls._old_env = os.environ.get("WORKBENCH_DB")
        os.environ["WORKBENCH_DB"] = str(db_path)
        os.environ["DISPATCH_DB"] = str(Path(cls.tmp_dir) / "dispatch.sqlite3")

        from app.store import store

        cls._original_path = store.path
        store.use_database(db_path)

        from app.main import app

        cls.client = TestClient(app)

    @classmethod
    def _restore_store(cls) -> None:
        from app.store import store

        store.path = cls._original_path
        if cls._old_env is None:
            os.environ.pop("WORKBENCH_DB", None)
        else:
            os.environ["WORKBENCH_DB"] = cls._old_env


class SeededNarrativeTests(_PickTestBase):
    """使用内置滚轮场景数据走完主叙事（退订 -> 申请 -> 领齐 -> 开工 -> 确认）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._start_isolated_db()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._restore_store()

    def _roller(self, spec: str) -> dict:
        resp = self.client.get("/api/pick/view")
        self.assertEqual(resp.status_code, 200)
        items = [p for p in resp.json()["items"] if p["规格型号"] == spec]
        self.assertEqual(len(items), 1, f"规格 {spec} 应唯一")
        return items[0]

    def test_01_view_groups_by_model_and_reports_three_quantities(self) -> None:
        resp = self.client.get("/api/pick/view", params={"plan_id": 4})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        models = [group["适用机型"] for group in data["groups"]]
        self.assertIn("日立HGP", models)
        self.assertIn("通力MiniSpace", models)

        roller_a = self._roller("Φ70×17-6201RS")
        self.assertEqual(roller_a["配件名称"], "滚轮")
        self.assertEqual(roller_a["适用机型"], "日立HGP")
        self.assertEqual(roller_a["在库数量"], 2)
        self.assertEqual(roller_a["预留数量"], 1)
        self.assertEqual(roller_a["可领数量"], 1)  # 两只同型滚轮，一只被老工单预留
        self.assertEqual(roller_a["reservations"][0]["来源单号"], "WO-20251120-007")

        coverage = data["plan"]
        line = next(
            line for line in coverage["requirements"]
            if line["规格型号"] == "Φ70×17-6201RS"
        )
        self.assertEqual(line["需求数量"], 2)
        self.assertEqual(line["已领凭据数量"], 0)
        self.assertEqual(line["缺口数量"], 2)
        self.assertFalse(coverage["齐件"])

    def test_02_same_name_different_specs_are_separate_lines(self) -> None:
        resp = self.client.get("/api/pick/view")
        rollers = [p for p in resp.json()["items"] if p["配件名称"] == "滚轮"]
        self.assertEqual(len(rollers), 2)
        specs = {p["规格型号"] for p in rollers}
        self.assertEqual(
            specs, {"Φ70×17-6201RS", "Φ62×16-6202RS"}
        )
        for roller in rollers:
            self.assertTrue(roller["适用机型"])

        # 按适用机型过滤只命中同名但不同规格的另一只
        resp = self.client.get("/api/pick/view", params={"model": "通力MiniSpace"})
        self.assertEqual(resp.json()["total"], 1)
        self.assertEqual(resp.json()["items"][0]["规格型号"], "Φ62×16-6202RS")

        coverage = self.client.get("/api/pick/plans/5/coverage").json()
        self.assertEqual(coverage["requirements"][0]["规格型号"], "Φ62×16-6202RS")
        self.assertEqual(coverage["requirements"][0]["需求数量"], 1)

    def test_03_late_cancellation_restores_available_from_one_to_two(self) -> None:
        resp = self.client.post("/api/pick/reservations/1/cancel")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["restored_quantity"], 1)
        self.assertIn("恢复可领数量 1", body["message"])

        roller_a = self._roller("Φ70×17-6201RS")
        self.assertEqual(roller_a["预留数量"], 0)
        self.assertEqual(roller_a["可领数量"], 2)  # 可领量从一只变为两只

        detail = self.client.get("/api/reservation/1")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["status"], "已撤销")

    def test_04_single_request_is_idempotent_and_keeps_original_credential(self) -> None:
        payload = {"plan_id": 4, "班组": "恒隆物业维保班组", "领用人": "王强"}
        first = self.client.post("/api/pick/requests", json=payload)
        self.assertEqual(first.status_code, 200)
        first_body = first.json()
        self.assertTrue(first_body["ok"])
        self.assertFalse(first_body["replayed"])
        request = first_body["request"]
        self.assertEqual(request["领用方式"], "按可供情况")
        self.assertTrue(request["凭据号"].startswith("LQ-"))
        self.assertEqual(request["lines"][0]["申请数量"], 2)
        self.assertEqual(request["lines"][0]["规格型号"], "Φ70×17-6201RS")
        credential = request["凭据号"]
        request_id = request["id"]

        # 同一维保计划重发（换中文键、换班组内容）仍拿到原数量和原凭据
        replay = self.client.post(
            "/api/pick/requests",
            json={"计划ID": 4, "班组": "别的班组", "领用人": "别人"},
        )
        self.assertEqual(replay.status_code, 200)
        replay_body = replay.json()
        self.assertTrue(replay_body["replayed"])
        self.assertEqual(replay_body["request"]["id"], request_id)
        self.assertEqual(replay_body["凭据号"], credential)
        self.assertEqual(replay_body["request"]["lines"][0]["申请数量"], 2)
        self.assertEqual(replay_body["request"]["班组"], "恒隆物业维保班组")

        listing = self.client.get("/api/pickrequest")
        self.assertEqual(listing.json()["total"], 1)

    def test_05_plan_confirmation_blocked_without_pick_credentials(self) -> None:
        resp = self.client.post("/api/pick/plans/4/confirm")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["ok"])
        self.assertEqual(resp.json()["status"], "待确认")
        self.assertFalse(resp.json()["coverage"]["齐件"])

        # 通用计划动作同样被齐件核验拦截
        action = self.client.post(
            "/api/plan/4/actions", json={"action": "提交维保计划"}
        )
        self.assertEqual(action.status_code, 200)
        self.assertFalse(action.json()["ok"])
        self.assertIn("缺 2", action.json()["message"])

        plan = self.client.get("/api/plan/4").json()
        self.assertEqual(plan["status"], "待确认")

    def test_06_first_formal_pick_issues_full_available_quantity(self) -> None:
        request = self.client.get("/api/pickrequest").json()["items"][0]
        resp = self.client.post(
            "/api/pick/issue", json={"request_id": request["id"], "领用人": "王强"}
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["ok"])
        record = body["record"]
        self.assertTrue(record["凭据号"].startswith("LL-"))
        self.assertEqual(len(record["lines"]), 1)
        self.assertEqual(record["lines"][0]["数量"], 2)
        self.assertEqual(record["领取方式"], "正式领件")
        self.assertTrue(body["coverage"]["齐件"])

        records = self.client.get("/api/pick/records", params={"plan_id": 4})
        self.assertEqual(len(records.json()), 1)
        self.assertEqual(records.json()[0]["凭据号"], record["凭据号"])

        roller_a = self._roller("Φ70×17-6201RS")
        self.assertEqual(roller_a["在库数量"], 0)  # 两只均已正式领出
        self.assertEqual(roller_a["累计领出数量"], 2)
        self.assertEqual(roller_a["可领数量"], 0)

    def test_07_register_work_start_links_credentials(self) -> None:
        resp = self.client.post(
            "/api/pick/plans/4/start",
            json={"班组": "恒隆物业维保班组", "负责人": "王强"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["ok"])
        workstart = body["workstart"]
        self.assertTrue(workstart["开工单号"].startswith("KG-"))
        self.assertEqual(workstart["计划ID"], 4)
        self.assertEqual(len(workstart["凭据列表"]), 1)

        listing = self.client.get("/api/workstart")
        self.assertEqual(listing.json()["total"], 1)
        self.assertEqual(listing.json()["items"][0]["status"], "已登记")

        plan = self.client.get("/api/plan/4").json()
        self.assertEqual(plan["状态"], "执行中")  # 业务状态登记开工

    def test_08_complete_credentials_confirm_plan(self) -> None:
        resp = self.client.post("/api/pick/plans/4/confirm")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["status"], "已确认")
        self.assertTrue(body["coverage"]["齐件"])

        plan = self.client.get("/api/plan/4").json()
        self.assertEqual(plan["status"], "已确认")
        self.assertFalse(plan["pending"])

        # 通用动作入口同样放行
        action = self.client.post(
            "/api/plan/4/actions", json={"action": "提交维保计划"}
        )
        self.assertTrue(action.json()["ok"])
        self.assertEqual(action.json()["entry"]["status"], "已确认")

    def test_09_view_aliases_and_generic_modules(self) -> None:
        for path in ("/api/pick", "/api/pick/view", "/api/pick/list"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertIn("groups", resp.json())

        for module, minimum in (
            ("planpart", 2),
            ("reservation", 1),
            ("pickrequest", 1),
            ("pickrecord", 1),
            ("partreturn", 0),
            ("workstart", 1),
        ):
            resp = self.client.get(f"/api/{module}")
            self.assertEqual(resp.status_code, 200, module)
            self.assertGreaterEqual(resp.json()["total"], minimum, module)

        checklist = self.client.get("/api/pick/plans/4/checklist")
        self.assertEqual(checklist.status_code, 200)
        self.assertTrue(checklist.json()["齐件"])

    def test_10_openapi_exposes_pick_contract(self) -> None:
        spec = self.client.get("/openapi.json").json()
        paths = spec["paths"]
        for path in (
            "/api/pick/view",
            "/api/pick/requests",
            "/api/pick/issue",
            "/api/pick/reservations/{reservation_id}/cancel",
            "/api/pick/plans/{plan_id}/confirm",
            "/api/pick/records/{record_id}/return",
        ):
            self.assertIn(path, paths, path)


class WorkflowRulesTests(_PickTestBase):
    """自定义数据验证补领分支、退回恢复、领用方式授权与边界规则。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls._start_isolated_db()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._restore_store()

    def _create_roller_scenario(self, *, stock: int = 2) -> tuple[int, int, int]:
        part = self.client.post(
            "/api/part",
            json={
                "values": {
                    "配件名称": "滚轮",
                    "规格型号": "BRANCH-Φ100",
                    "适用机型": "分支测试机型",
                    "现有数量": stock,
                }
            },
        ).json()["entry"]
        plan = self.client.post(
            "/api/plan",
            json={
                "values": {
                    "电梯编号": "TJ-BRANCH-1",
                    "维保类型": "滚轮更换",
                    "计划日期": "2026-12-22",
                    "维保单位": "分支班组",
                    "维保人员": "小赵",
                }
            },
        ).json()["entry"]
        self.client.post(
            "/api/planpart",
            json={
                "values": {
                    "计划ID": plan["id"],
                    "配件名称": "滚轮",
                    "规格型号": "BRANCH-Φ100",
                    "适用机型": "分支测试机型",
                    "需求数量": 2,
                }
            },
        )
        reservation = self.client.post(
            "/api/pick/reservations",
            json={
                "items": [
                    {
                        "part_id": part["id"],
                        "配件名称": "滚轮",
                        "规格型号": "BRANCH-Φ100",
                        "适用机型": "分支测试机型",
                        "数量": 1,
                    }
                ],
                "来源类型": "维修工单",
                "来源单号": "WO-OLD-BRANCH",
                "经办人": "老仓管",
            },
        ).json()["reservations"][0]
        return part["id"], plan["id"], reservation["id"]

    def test_branch_a_hold_one_partial_then_supplement_after_cancellation(self) -> None:
        _part_id, plan_id, old_res_id = self._create_roller_scenario()

        view = self.client.get("/api/pick/view", params={"plan_id": plan_id}).json()
        item = next(p for p in view["items"] if p["规格型号"] == "BRANCH-Φ100")
        self.assertEqual((item["在库数量"], item["预留数量"], item["可领数量"]), (2, 1, 1))

        # 班组只提交一次按可供情况申请；申请时可领快照为 1
        req_body = self.client.post(
            "/api/pick/requests", json={"plan_id": plan_id, "领用人": "小赵"}
        ).json()
        request = req_body["request"]
        self.assertEqual(request["lines"][0]["申请数量"], 2)
        self.assertEqual(request["lines"][0]["可领快照"], 1)

        # 仓库同意先保住当时的一只
        hold = self.client.post(f"/api/pick/requests/{request['id']}/hold")
        self.assertEqual(hold.status_code, 200)
        hold_res_id = hold.json()["reservations"][0]["id"]

        # 首次正式领件按可用量发 1，核销申请名下预留
        issue1 = self.client.post(
            "/api/pick/issue", json={"request_id": request["id"]}
        ).json()
        self.assertEqual(issue1["record"]["lines"][0]["数量"], 1)
        self.assertEqual(issue1["coverage"]["requirements"][0]["缺口数量"], 1)
        self.assertFalse(issue1["coverage"]["齐件"])
        self.assertFalse(
            self.client.post(f"/api/pick/plans/{plan_id}/confirm").json()["ok"]
        )

        # 已全部领取的预留不能撤销，必须走退回
        fulfilled = self.client.post(f"/api/pick/reservations/{hold_res_id}/cancel")
        self.assertEqual(fulfilled.status_code, 409)
        self.assertIn("退回记录", fulfilled.json()["detail"])

        # 老工单迟到退订：撤销其未领取预留，恢复 1 只
        cancel_old = self.client.post(f"/api/pick/reservations/{old_res_id}/cancel")
        self.assertEqual(cancel_old.status_code, 200)
        self.assertEqual(cancel_old.json()["restored_quantity"], 1)

        # 班组继续补领剩余 1 只
        issue2 = self.client.post(
            "/api/pick/issue",
            json={"request_id": request["id"], "领取方式": "补领"},
        ).json()
        self.assertEqual(issue2["record"]["lines"][0]["数量"], 1)
        self.assertTrue(issue2["coverage"]["齐件"])
        self.assertEqual(issue2["request"]["status"], "已齐件")

        # 重发申请仍是原单原凭据
        replay = self.client.post(
            "/api/pick/requests", json={"plan_id": plan_id}
        ).json()
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["凭据号"], request["凭据号"])

        # 齐件后计划确认
        confirmed = self.client.post(f"/api/pick/plans/{plan_id}/confirm").json()
        self.assertTrue(confirmed["ok"])
        self.assertEqual(confirmed["status"], "已确认")

        item = next(
            p
            for p in self.client.get("/api/pick/view").json()["items"]
            if p["规格型号"] == "BRANCH-Φ100"
        )
        self.assertEqual(item["在库数量"], 0)
        self.assertEqual(item["累计领出数量"], 2)

    def test_return_record_restores_pickable_and_reduces_coverage(self) -> None:
        part = self.client.post(
            "/api/part",
            json={
                "values": {
                    "配件名称": "滚轮",
                    "规格型号": "RET-Φ80",
                    "适用机型": "退回机型",
                    "现有数量": 2,
                }
            },
        ).json()["entry"]
        plan = self.client.post(
            "/api/plan",
            json={
                "values": {
                    "电梯编号": "TJ-RET-1", "维保类型": "换轮",
                    "计划日期": "2026-12-23",
                }
            },
        ).json()["entry"]
        self.client.post(
            "/api/planpart",
            json={
                "values": {
                    "计划ID": plan["id"], "配件名称": "滚轮",
                    "规格型号": "RET-Φ80", "适用机型": "退回机型", "需求数量": 1,
                }
            },
        )

        # 无申请直接正式领件 1
        issue = self.client.post(
            "/api/pick/issue",
            json={
                "plan_id": plan["id"],
                "items": [
                    {"part_id": part["id"], "配件名称": "滚轮",
                     "规格型号": "RET-Φ80", "适用机型": "退回机型", "数量": 1}
                ],
            },
        )
        self.assertEqual(issue.status_code, 200, issue.text)
        record_id = issue.json()["record"]["id"]
        self.assertTrue(issue.json()["coverage"]["齐件"])
        self.assertTrue(
            self.client.post(f"/api/pick/plans/{plan['id']}/confirm").json()["ok"]
        )

        # 已领走部件没有退回记录前，在库只剩 1；办理退回后重新计入可领
        item = next(
            p
            for p in self.client.get("/api/pick/view").json()["items"]
            if p["规格型号"] == "RET-Φ80"
        )
        self.assertEqual(item["在库数量"], 1)

        ret = self.client.post(
            f"/api/pick/records/{record_id}/return",
            json={"退回人": "小赵", "原因": "规格不符退回"},
        )
        self.assertEqual(ret.status_code, 200, ret.text)
        self.assertEqual(ret.json()["return"]["数量合计"], 1)

        item = next(
            p
            for p in self.client.get("/api/pick/view").json()["items"]
            if p["规格型号"] == "RET-Φ80"
        )
        self.assertEqual(item["在库数量"], 2)
        self.assertEqual(item["可领数量"], 2)
        self.assertEqual(item["returns"][0]["退回单号"], ret.json()["退回单号"])

        # 退回后凭据不再覆盖需求，计划回到待确认语义（再次确认被拦截）
        coverage = self.client.get(
            f"/api/pick/plans/{plan['id']}/coverage"
        ).json()
        self.assertFalse(coverage["齐件"])
        again = self.client.post(f"/api/pick/plans/{plan['id']}/confirm").json()
        self.assertFalse(again["ok"])
        self.assertEqual(self.client.get(f"/api/plan/{plan['id']}").json()["status"], "已确认")
        # 注意：计划此前已确认；齐件核验只在「提交维保计划」动作时拦截状态迁移，
        # 不回退已确认状态——补领齐件后无需重复变更。

        # 重复退回被拒绝
        duplicate = self.client.post(f"/api/pick/records/{record_id}/return", json={})
        self.assertEqual(duplicate.status_code, 409)

    def test_authorized_modes_reserve_and_counter_are_supported(self) -> None:
        part = self.client.post(
            "/api/part",
            json={
                "values": {
                    "配件名称": "滚轮", "规格型号": "MODE-Φ50",
                    "适用机型": "模式机型", "现有数量": 3,
                }
            },
        ).json()["entry"]
        plan_reserve = self.client.post(
            "/api/plan",
            json={"values": {"电梯编号": "TJ-MODE-1", "维保类型": "预留", "计划日期": "2026-12-24"}},
        ).json()["entry"]

        reserve_req = self.client.post(
            "/api/pick/requests",
            json={
                "plan_id": plan_reserve["id"],
                "mode": "事先预留",
                "items": [
                    {"part_id": part["id"], "配件名称": "滚轮",
                     "规格型号": "MODE-Φ50", "适用机型": "模式机型", "数量": 2}
                ],
            },
        )
        self.assertEqual(reserve_req.status_code, 200, reserve_req.text)
        req = reserve_req.json()["request"]
        self.assertEqual(req["领用方式"], "事先预留")
        self.assertEqual(len(req["hold_ids"]), 1)

        item = next(
            p for p in self.client.get("/api/pick/view").json()["items"]
            if p["规格型号"] == "MODE-Φ50"
        )
        self.assertEqual(item["在库数量"], 3)  # 预留不动在库
        self.assertEqual(item["预留数量"], 2)
        self.assertEqual(item["可领数量"], 1)

        plan_counter = self.client.post(
            "/api/plan",
            json={"values": {"电梯编号": "TJ-MODE-2", "维保类型": "柜台", "计划日期": "2026-12-25"}},
        ).json()["entry"]
        counter_req = self.client.post(
            "/api/pick/requests",
            json={
                "plan_id": plan_counter["id"],
                "mode": "柜台即办",
                "items": [
                    {"part_id": part["id"], "配件名称": "滚轮",
                     "规格型号": "MODE-Φ50", "适用机型": "模式机型", "数量": 1}
                ],
            },
        )
        self.assertEqual(counter_req.status_code, 200, counter_req.text)
        self.assertEqual(counter_req.json()["request"]["status"], "已齐件")
        counter_records = self.client.get("/api/pick/records").json()
        self.assertEqual(len(counter_records), 1)
        self.assertEqual(counter_records[0]["领取方式"], "柜台即办")

        item = next(
            p for p in self.client.get("/api/pick/view").json()["items"]
            if p["规格型号"] == "MODE-Φ50"
        )
        self.assertEqual(item["在库数量"], 2)  # 柜台即办立即出库

        bad = self.client.post(
            "/api/pick/requests", json={"plan_id": plan_counter["id"], "mode": "不存在的方式"}
        )
        self.assertEqual(bad.status_code, 422)

    def test_generic_reservation_action_and_backward_compatible_plan_confirm(self) -> None:
        # 通用资源接口直接登记预留，再用通用动作撤销
        created = self.client.post(
            "/api/reservation",
            json={
                "values": {
                    "预留单号": "YL-GENERIC-1",
                    "来源类型": "维修工单",
                    "来源单号": "WO-GENERIC",
                    "配件名称": "滚轮",
                    "规格型号": "GEN-Φ30",
                    "适用机型": "通用接口机型",
                    "预留数量": 1,
                }
            },
        )
        self.assertTrue(created.json()["ok"])
        res_id = created.json()["entry"]["id"]
        action = self.client.post(
            f"/api/reservation/{res_id}/actions", json={"action": "撤销预留"}
        )
        self.assertEqual(action.status_code, 200)
        self.assertTrue(action.json()["ok"])
        self.assertEqual(action.json()["entry"]["status"], "已撤销")

        # 没有登记用料需求的计划，确认动作保持原有契约直接放行
        plan = self.client.post(
            "/api/plan",
            json={
                "values": {
                    "电梯编号": "TJ-COMPAT-1",
                    "维保类型": "常规保养",
                    "计划日期": "2026-12-26",
                    "维保人员": "老周",
                }
            },
        ).json()["entry"]
        confirmed = self.client.post(
            f"/api/plan/{plan['id']}/actions", json={"action": "提交维保计划"}
        )
        self.assertEqual(confirmed.status_code, 200)
        self.assertTrue(confirmed.json()["ok"])
        self.assertEqual(confirmed.json()["entry"]["status"], "已确认")

        # 不存在的计划申请返回 404
        missing = self.client.post("/api/pick/requests", json={"plan_id": 999999})
        self.assertEqual(missing.status_code, 404)

    def test_same_name_specs_coverage_checked_independently(self) -> None:
        plan = self.client.post(
            "/api/plan",
            json={
                "values": {
                    "电梯编号": "TJ-SPEC-1", "维保类型": "双规格",
                    "计划日期": "2026-12-27",
                }
            },
        ).json()["entry"]
        part_ids = {}
        for spec in ("SPEC-A", "SPEC-B"):
            self.client.post(
                "/api/planpart",
                json={
                    "values": {
                        "计划ID": plan["id"], "配件名称": "滚轮",
                        "规格型号": spec, "适用机型": "规格机型", "需求数量": 1,
                    }
                },
            )
            part = self.client.post(
                "/api/part",
                json={
                    "values": {
                        "配件名称": "滚轮", "规格型号": spec,
                        "适用机型": "规格机型", "现有数量": 1,
                    }
                },
            ).json()["entry"]
            part_ids[spec] = part["id"]

        # 只领 SPEC-A：确认必须失败，且缺口明确指向 SPEC-B
        partial = self.client.post(
            "/api/pick/issue",
            json={
                "plan_id": plan["id"],
                "items": [
                    {"part_id": part_ids["SPEC-A"], "配件名称": "滚轮",
                     "规格型号": "SPEC-A", "适用机型": "规格机型", "数量": 1}
                ],
            },
        )
        self.assertEqual(partial.status_code, 200, partial.text)
        blocked = self.client.post(f"/api/pick/plans/{plan['id']}/confirm").json()
        self.assertFalse(blocked["ok"])
        gap_specs = {line["规格型号"] for line in blocked["coverage"]["requirements"] if line["缺口数量"]}
        self.assertEqual(gap_specs, {"SPEC-B"})

        # 补领 SPEC-B 后齐件
        supplemented = self.client.post(
            "/api/pick/issue",
            json={
                "plan_id": plan["id"],
                "领取方式": "补领",
                "items": [
                    {"part_id": part_ids["SPEC-B"], "配件名称": "滚轮",
                     "规格型号": "SPEC-B", "适用机型": "规格机型", "数量": 1}
                ],
            },
        )
        self.assertEqual(supplemented.status_code, 200, supplemented.text)
        confirmed = self.client.post(f"/api/pick/plans/{plan['id']}/confirm").json()
        self.assertTrue(confirmed["ok"], confirmed)
        self.assertEqual(confirmed["status"], "已确认")


if __name__ == "__main__":
    unittest.main()
