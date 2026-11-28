"""批量物料预留 - 木构班施工领料批次全链路确定性测试。

叙事主线：
1. 木构班从审核方案材料明细挑 8 块防火板 + 10 个角接头，建立关联方案、
   可判断开工的施工领料批次；
2. 防火板/普通板各按审核规格扣量，未审核规格被拒绝；
3. 同一批出现两种库存结果：防火板可交割、角接头等待补货；
4. 领用单号重送只记第一次的扣量（幂等，不重复扣减）；
5. 隔壁班先领走 6 个角接头；库房视角给出能取走/在等待，
   并判定未交割防火板被锁定、隔壁班领不走；
6. 补货节点入账后，用最初领用号续领并交割，核对实发数量与待开工节点；
7. 节点收齐规定用料才就绪。
"""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services import material_reserve as engine
from app.services import service_for
from app.store import store
from app.seed import SEED_ROWS

DESIGN_ID = 4
BOOTH = "BOOT-C01"
NODE = "木构墙体搭建"
TEAM = "木构班"
NEIGHBOR = "隔壁班"

FIRE = ("防火板", "FPB-12mm")
PLAIN = ("普通板", "PB-9mm")
CORNER = ("角接头", "CJ-40")

# 预留相关三张表的种子基线，每个用例前恢复，避免跨用例库存累积互相干扰
_BASELINE = {
    table: copy.deepcopy(SEED_ROWS.get(table, []))
    for table in (engine.STOCK_TABLE, engine.BATCH_TABLE, engine.LEDGER_TABLE)
}


def reset_reserve_tables():
    for table, rows in _BASELINE.items():
        store.rows(table)[:] = copy.deepcopy(rows)
    # 自增号从基线最大 id 重新计数
    for table in (engine.STOCK_TABLE, engine.BATCH_TABLE, engine.LEDGER_TABLE):
        rows = store.rows(table)
        store._id_counters[table] = max((int(r.get("id", 0)) for r in rows), default=0)


class ReserveTestCase(unittest.TestCase):
    def setUp(self):
        reset_reserve_tables()


def stock_row(name, spec):
    return next(s for s in store.rows(engine.STOCK_TABLE)
                if s["物料名称"] == name and s["规格型号"] == spec)


def make_batch(items, requisition_no=""):
    result = engine.create_batch(
        design_id=DESIGN_ID, construction_node=NODE, team=TEAM,
        items=items, requisition_no=requisition_no,
    )
    assert result["ok"], result.get("reason")
    return result["batch"]["id"]


class TestBatchCreationFromAuditedDesign(ReserveTestCase):
    """建批：只能从审核方案的材料明细挑规格和数量。"""

    def test_design_must_be_audited(self):
        result = engine.create_batch(
            design_id=999, construction_node=NODE, team=TEAM,
            items=[{"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 1}])
        self.assertFalse(result["ok"])
        self.assertIn("未审核", result["reason"])

    def test_spec_must_match_audited_material_detail(self):
        # 防火板按未审核规格申领，必须拒绝，不允许替用
        result = engine.create_batch(
            design_id=DESIGN_ID, construction_node=NODE, team=TEAM,
            items=[{"物料名称": "防火板", "规格型号": "FPB-99mm", "申请数量": 8}])
        self.assertFalse(result["ok"])
        self.assertIn("不在方案", result["reason"])

    def test_batch_links_design_and_construction_node(self):
        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 2}])
        batch = store.find(engine.BATCH_TABLE, batch_id)
        self.assertEqual(batch["关联方案id"], DESIGN_ID)
        self.assertEqual(batch["关联展位"], BOOTH)
        self.assertEqual(batch["施工节点"], NODE)
        self.assertEqual(batch["status"], engine.BATCH_DRAFT)

    def test_duplicate_material_in_one_batch_rejected(self):
        result = engine.create_batch(
            design_id=DESIGN_ID, construction_node=NODE, team=TEAM,
            items=[
                {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 1},
                {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 2},
            ])
        self.assertFalse(result["ok"])
        self.assertIn("重复", result["reason"])


class TestTwoStockOutcomesInOneBatch(ReserveTestCase):
    """同一批出现两种库存结果：能取走的可交割，缺料的等待补货。"""

    def test_reservation_splits_reserved_and_waiting(self):
        # 初始：防火板可领12、角接头可领10
        fire_before = engine.available_qty(stock_row(*FIRE))
        corner_before = engine.available_qty(stock_row(*CORNER))

        # 隔壁班先领走6个角接头：角接头实物降为4
        engine.team_pickup(team=NEIGHBOR, material_name=CORNER[0], spec=CORNER[1], qty=6)

        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 8},
            {"物料名称": CORNER[0], "规格型号": CORNER[1], "申请数量": 10},
        ], requisition_no="REQ-MAIN-01")
        result = engine.submit_reservation(batch_id)
        self.assertTrue(result["ok"], result.get("reason"))

        statuses = {line["物料名称"]: line["line_status"] for line in result["batch"]["明细"]}
        self.assertEqual(statuses["防火板"], engine.LINE_RESERVED)
        self.assertEqual(statuses["角接头"], engine.LINE_WAITING)

        # 同一批两种库存结果：防火板8个全部可交割；角接头只锁到4个、等待6个
        corner_line = next(l for l in result["batch"]["明细"] if l["物料名称"] == "角接头")
        self.assertEqual(corner_line["预留数量"], 4)
        self.assertEqual(corner_line["等待数量"], 6)

        # 预留只加锁：防火板可领量下降8，角接头仅剩的4个被全部锁定、可领量归零
        self.assertEqual(engine.available_qty(stock_row(*FIRE)), fire_before - 8)
        self.assertEqual(stock_row(*FIRE)["预留数量"], 8)
        self.assertEqual(engine.available_qty(stock_row(*CORNER)), corner_before - 6 - 4)
        self.assertEqual(stock_row(*CORNER)["预留数量"], 4)

        # 实物库存：防火板未因预留减少；角接头此前被隔壁班领走6后为4
        self.assertEqual(stock_row(*FIRE)["库存数量"], 12)
        self.assertEqual(stock_row(*CORNER)["库存数量"], 4)

        # 批次进入预留中且因等待项标记异常
        self.assertEqual(result["batch"]["status"], engine.BATCH_RESERVED)
        self.assertTrue(result["batch"]["abnormal"])


class TestBoardTypesDeductedByAuditedSpec(ReserveTestCase):
    """防火板和普通板必须各按审核规格独立扣量，互不串用。"""

    def test_fire_and_plain_board_separate_deduction(self):
        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 3},
            {"物料名称": PLAIN[0], "规格型号": PLAIN[1], "申请数量": 5},
        ])
        result = engine.submit_reservation(batch_id)
        self.assertTrue(result["ok"])
        fire_line = next(l for l in result["batch"]["明细"] if l["物料名称"] == "防火板")
        plain_line = next(l for l in result["batch"]["明细"] if l["物料名称"] == "普通板")
        self.assertEqual(fire_line["预留数量"], 3)
        self.assertEqual(plain_line["预留数量"], 5)
        self.assertEqual(stock_row(*FIRE)["预留数量"] >= 3, True)
        self.assertEqual(stock_row(*PLAIN)["预留数量"] >= 5, True)
        # 两类板规格不同，分别锁定在各自库存行
        self.assertNotEqual(stock_row(*FIRE)["规格型号"], stock_row(*PLAIN)["规格型号"])


class TestRequisitionResendIdempotent(ReserveTestCase):
    """领用单号重送只记第一次的扣量。"""

    def test_resend_does_not_deduct_twice(self):
        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 4},
        ], requisition_no="REQ-IDEM-01")
        first = engine.submit_reservation(batch_id)
        self.assertTrue(first["ok"])
        locked_after_first = stock_row(*FIRE)["预留数量"]
        avail_after_first = engine.available_qty(stock_row(*FIRE))

        again = engine.resend_reservation(batch_id)
        self.assertTrue(again["ok"])
        self.assertTrue(again["idempotent"])
        # 重送后预留锁与可领量都不变
        self.assertEqual(stock_row(*FIRE)["预留数量"], locked_after_first)
        self.assertEqual(engine.available_qty(stock_row(*FIRE)), avail_after_first)

        # 流水中重送动作扣减量为0，首次预留动作只出现一次
        ledger = engine.list_ledger(batch_id)
        first_reserve = [e for e in ledger if e["动作类型"] == "首次预留"]
        resends = [e for e in ledger if e["动作类型"] == "重送预留"]
        self.assertEqual(len(first_reserve), 1)
        self.assertEqual(len(resends), 1)
        self.assertEqual(resends[0]["扣减数量"], 0)
        self.assertEqual(first_reserve[0]["扣减数量"], 4)

    def test_resend_multi_line_records_zero_deduction_per_material(self):
        # 多物料批次重送：每种物料各回放一条零扣量重送，库存锁保持不变
        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 2},
            {"物料名称": PLAIN[0], "规格型号": PLAIN[1], "申请数量": 3},
        ], requisition_no="REQ-IDEM-MULTI")
        engine.submit_reservation(batch_id)
        fire_locked = stock_row(*FIRE)["预留数量"]
        plain_locked = stock_row(*PLAIN)["预留数量"]

        result = engine.resend_reservation(batch_id)
        self.assertTrue(result["idempotent"])

        resends = [e for e in engine.list_ledger(batch_id) if e["动作类型"] == "重送预留"]
        self.assertEqual(len(resends), 2)
        self.assertTrue(all(e["扣减数量"] == 0 for e in resends))
        # 锁量与可领量均未因重送改变
        self.assertEqual(stock_row(*FIRE)["预留数量"], fire_locked)
        self.assertEqual(stock_row(*PLAIN)["预留数量"], plain_locked)


class TestNeighborPickupAndLockedFireboard(ReserveTestCase):
    """隔壁班先领角接头；未交割防火板被锁定，隔壁班领不走。"""

    def test_neighbor_pickup_corner_and_locked_fireboard(self):
        # 隔壁班先领走 6 个角接头，再由木构班提交预留
        pick = engine.team_pickup(team=NEIGHBOR, material_name=CORNER[0], spec=CORNER[1], qty=6)
        self.assertTrue(pick["ok"], pick.get("reason"))
        self.assertEqual(stock_row(*CORNER)["库存数量"], 4)

        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 8},
            {"物料名称": CORNER[0], "规格型号": CORNER[1], "申请数量": 10},
        ], requisition_no="REQ-LOCK-01")
        engine.submit_reservation(batch_id)

        # 角接头实物4个全部被本批预留锁定，隔壁班不能再动用这把锁
        self.assertEqual(stock_row(*CORNER)["预留数量"], 4)
        self.assertEqual(engine.available_qty(stock_row(*CORNER)), 0)

        # 库房视角：本批能取走的是防火板（含已锁4个角接头），在等的是角接头剩余6个
        view = engine.warehouse_view(batch_id)
        self.assertTrue(view["ok"])
        can_take_names = [l["物料名称"] for l in view["can_take_lines"]]
        waiting_names = [l["物料名称"] for l in view["waiting_lines"]]
        self.assertIn("防火板", can_take_names)
        self.assertIn("角接头", can_take_names)
        self.assertIn("角接头", waiting_names)

        # 未交割防火板：实物12、被锁8，隔壁班可领仅4，锁定的8件领不走
        fire_check = next(c for c in view["fireboard_availability"] if c["物料名称"] == "防火板")
        self.assertEqual(fire_check["实物库存"], 12)
        self.assertEqual(fire_check["未交割预留锁定"], 8)
        self.assertEqual(fire_check["隔壁班可领"], 4)

        cross = engine.cross_team_fireboard_check()
        fire_cross = next(c for c in cross if c["物料名称"] == "防火板")
        self.assertEqual(fire_cross["隔壁班可领"], 4)
        self.assertTrue(fire_cross["可领走"])

    def test_neighbor_cannot_take_more_than_on_hand(self):
        # 普通板实物20，隔壁班想领100件应被拒
        result = engine.team_pickup(team=NEIGHBOR, material_name=PLAIN[0], spec=PLAIN[1], qty=100)
        self.assertFalse(result["ok"])


class TestNodeGateBlocksUntilMaterialsComplete(ReserveTestCase):
    """进度节点要收齐规定用料才算就绪。"""

    def test_node_not_ready_while_waiting(self):
        # 隔壁班先领6个角接头，令木构班10个角接头只能锁4、等待6
        engine.team_pickup(team=NEIGHBOR, material_name=CORNER[0], spec=CORNER[1], qty=6)
        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 8},
            {"物料名称": CORNER[0], "规格型号": CORNER[1], "申请数量": 10},
        ], requisition_no="REQ-GATE-01")
        engine.submit_reservation(batch_id)
        gate = engine.node_readiness(batch_id)
        self.assertFalse(gate["ready"])
        self.assertEqual(gate["construction_node"], NODE)
        missing_names = [m["物料名称"] for m in gate["missing"]]
        self.assertIn("角接头", missing_names)
        # 全部未交割，实发为0
        self.assertEqual(gate["total_issued"], 0)

    def test_issue_reserved_emits_physical_stock(self):
        batch_id = make_batch([
            {"物料名称": PLAIN[0], "规格型号": PLAIN[1], "申请数量": 6},
        ])
        engine.submit_reservation(batch_id)
        before_on_hand = stock_row(*PLAIN)["库存数量"]
        result = engine.issue_reserved(batch_id)
        self.assertTrue(result["ok"], result.get("reason"))
        # 交割后实物减少、预留锁释放
        self.assertEqual(stock_row(*PLAIN)["库存数量"], before_on_hand - 6)
        self.assertEqual(stock_row(*PLAIN)["预留数量"], 0)
        line = result["batch"]["明细"][0]
        self.assertEqual(line["line_status"], engine.LINE_ISSUED)
        self.assertEqual(line["实发数量"], 6)
        self.assertEqual(result["batch"]["status"], engine.BATCH_ISSUED)


class TestRestockThenContinueWithOriginalRequisition(ReserveTestCase):
    """补货节点入账后，用最初领用号续领和重送，核对实发与待开工节点。"""

    def test_full_restock_continue_and_node_ready(self):
        # 隔壁班先领走6个角接头，造成角接头实物只有4
        engine.team_pickup(team=NEIGHBOR, material_name=CORNER[0], spec=CORNER[1], qty=6)

        batch_id = make_batch([
            {"物料名称": FIRE[0], "规格型号": FIRE[1], "申请数量": 8},
            {"物料名称": CORNER[0], "规格型号": CORNER[1], "申请数量": 10},
        ], requisition_no="REQ-FULL-01")
        engine.submit_reservation(batch_id)

        # 先把已锁定的料（防火板8 + 角接头4）交割掉
        engine.issue_reserved(batch_id)
        gate_before = engine.node_readiness(batch_id)
        self.assertFalse(gate_before["ready"])
        # 已实发 8 防火板 + 4 角接头 = 12，角接头还差6
        self.assertEqual(gate_before["total_issued"], 12)
        corner_missing = next(m for m in gate_before["missing"] if m["物料名称"] == "角接头")
        self.assertEqual(corner_missing["缺口"], 6)

        # 补货节点入账：角接头补6个（实物0+6=6，恰好覆盖等待量）
        restock = engine.restock_in(material_name=CORNER[0], spec=CORNER[1], qty=6)
        self.assertTrue(restock["ok"])
        self.assertEqual(stock_row(*CORNER)["库存数量"], 6)

        # 用最初领用号续领并交割
        cont = engine.continue_pickup(batch_id)
        self.assertTrue(cont["ok"], cont.get("reason"))
        self.assertEqual(cont["requisition_no"], "REQ-FULL-01")
        corner_issued = next(l for l in cont["batch"]["明细"] if l["物料名称"] == "角接头")
        self.assertEqual(corner_issued["实发数量"], 10)
        self.assertEqual(corner_issued["line_status"], engine.LINE_ISSUED)

        # 批次全部发料，节点收齐18件规定用料，开工就绪
        self.assertEqual(cont["batch"]["status"], engine.BATCH_ISSUED)
        gate = cont["node_gate"]
        self.assertTrue(gate["ready"])
        self.assertEqual(gate["total_required"], 18)
        self.assertEqual(gate["total_issued"], 18)
        self.assertEqual(gate["missing"], [])

        # 续领流水沿用最初领用单号
        ledger = engine.list_ledger(batch_id)
        continue_entries = [e for e in ledger if e["动作类型"] in ("续领预留", "续领交割")]
        self.assertTrue(continue_entries)
        self.assertTrue(all(e["领用单号"] == "REQ-FULL-01" for e in continue_entries))

    def test_partial_restock_keeps_node_waiting(self):
        # 隔壁班先领6个，木构班预留10个只能锁4、等待6
        engine.team_pickup(team=NEIGHBOR, material_name=CORNER[0], spec=CORNER[1], qty=6)
        batch_id = make_batch([
            {"物料名称": CORNER[0], "规格型号": CORNER[1], "申请数量": 10},
        ], requisition_no="REQ-PART-01")
        engine.submit_reservation(batch_id)
        # 先交割已锁定的4个，等待量仍为6
        engine.issue_reserved(batch_id)
        # 只补4个：实物0+4=4，续领只能补4，仍缺2
        engine.restock_in(material_name=CORNER[0], spec=CORNER[1], qty=4)
        cont = engine.continue_pickup(batch_id)
        self.assertTrue(cont["ok"])
        self.assertEqual(len(cont["still_waiting"]), 1)
        self.assertEqual(cont["still_waiting"][0]["仍缺"], 2)
        self.assertFalse(cont["node_gate"]["ready"])
        self.assertEqual(cont["batch"]["status"], engine.BATCH_RESERVED)
        # 已实发 4(首批) + 4(续领) = 8
        corner_line = next(l for l in cont["batch"]["明细"] if l["物料名称"] == "角接头")
        self.assertEqual(corner_line["实发数量"], 8)


class TestServiceAndGenericResourceIntegration(ReserveTestCase):
    """服务注册与通用资源动作分派。"""

    def test_service_registered(self):
        svc = service_for(engine.BATCH_TABLE)
        self.assertIsNotNone(svc)
        self.assertEqual(svc.ENTITY, "施工领料批次")

    def test_generic_run_action_dispatches_to_engine(self):
        svc = service_for(engine.BATCH_TABLE)
        batch_id = make_batch([
            {"物料名称": PLAIN[0], "规格型号": PLAIN[1], "申请数量": 2}])
        entry, message = svc.run_action(batch_id, "提交预留")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], engine.BATCH_RESERVED)

    def test_unknown_action_rejected(self):
        svc = service_for(engine.BATCH_TABLE)
        batch_id = make_batch([
            {"物料名称": PLAIN[0], "规格型号": PLAIN[1], "申请数量": 1}])
        entry, message = svc.run_action(batch_id, "不存在的动作")
        self.assertIsNone(entry)

    def test_domain_snapshot_contains_stock(self):
        svc = service_for(engine.BATCH_TABLE)
        snapshot = svc.domain_snapshot()
        self.assertIn("stocks", snapshot)
        self.assertGreaterEqual(len(snapshot["stocks"]), 3)

    def test_generic_create_entry_blocked(self):
        # 通用扁平建批无法表达材料明细与方案关联，必须引导到专用端点
        svc = service_for(engine.BATCH_TABLE)
        entry, errors = svc.create_entry({"领用单号": "X", "申请班组": "木构班"})
        self.assertIsNone(entry)
        self.assertTrue(errors)
        self.assertIn("专用建批接口", errors[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
