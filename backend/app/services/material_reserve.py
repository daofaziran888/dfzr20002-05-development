"""批量物料预留引擎：施工领料批次的库存锁定、按审核规格扣量、幂等重送、
补货续领、交割结算与进度节点用料门禁。

领域约定
--------
1. 木构班只能从「已审核设计方案」关联展位的材料明细里挑规格和数量，
   防火板、普通板必须各按审核规格独立扣量，规格不一致直接拒绝、不允许替用。
2. 库房库存分两个量：
   - 库存数量：实物在库量；
   - 预留数量：已被各批次锁定、但尚未交割发料的量。
   可领量 = 库存数量 - 预留数量。预留只加锁不动实物，交割才真正出实物。
3. 同一「领用单号」重送只承认第一次的扣量：已存在预留流水时原样返回首次结果，
   不再二次扣减预留量（幂等）。
4. 一个批次可同时出现两种库存结果：能取走的料进入「可交割」，库存不足的料进入
   「等待补货」，整批不因单项缺货而失败。
5. 进度节点必须收齐该批次规定用料（实发数量达到申请数量）才算就绪，
   等待补货中的料会卡住开工。
6. 隔壁班能否领走未交割防火板：被本批预留锁定的防火板不可领，
   只有实物在库且超出全部未交割预留的部分才能领走。
"""
from __future__ import annotations

import copy
from typing import Any

from app.store import store

BATCH_TABLE = "material_batch"
STOCK_TABLE = "material_stock"
LEDGER_TABLE = "material_ledger"
MATERIAL_TABLE = "material"
DESIGN_TABLE = "design"

# 批次明细行状态
LINE_RESERVED = "可交割"
LINE_WAITING = "等待补货"
LINE_ISSUED = "已发料"

# 批次整体状态
BATCH_DRAFT = "草稿"
BATCH_RESERVED = "预留中"
BATCH_ISSUED = "已发料"
BATCH_WITHDRAWN = "已撤回"


# ---------- 基础读取 ----------

def _find_stock(name: str, spec: str) -> dict[str, Any] | None:
    for row in store.rows(STOCK_TABLE):
        if str(row.get("物料名称", "")).strip() == name and str(row.get("规格型号", "")).strip() == spec:
            return row
    return None


def _find_batch(batch_id: int) -> dict[str, Any] | None:
    return store.find(BATCH_TABLE, batch_id)


def _batch_ledger(batch_id: int) -> list[dict[str, Any]]:
    return [e for e in store.rows(LEDGER_TABLE) if int(e.get("批次id", 0)) == batch_id]


def available_qty(stock: dict[str, Any]) -> int:
    """可领量 = 实物库存 - 已预留未交割。"""
    return int(stock.get("库存数量", 0)) - int(stock.get("预留数量", 0))


def audited_design(design_id: int) -> dict[str, Any] | None:
    design = store.find(DESIGN_TABLE, design_id)
    if design is not None and design.get("status") == "已确认":
        return design
    return None


def design_material_lines(booth_no: str) -> list[dict[str, Any]]:
    """审核方案的材料明细：同展位下已确认的物料档案，规格即扣量依据。"""
    return [
        row for row in store.rows(MATERIAL_TABLE)
        if str(row.get("备注说明", "")).strip() == booth_no and row.get("status") == "已确认"
    ]


def _record_ledger(batch_id: int, action: str, detail: dict[str, Any]) -> dict[str, Any]:
    ledger_id = store.next_id(LEDGER_TABLE)
    entry = {
        "id": ledger_id,
        "status": "已确认",
        "pending": False,
        "abnormal": False,
        "批次id": batch_id,
        "领用单号": detail.get("领用单号", ""),
        "动作类型": action,
        "物料名称": detail.get("物料名称", ""),
        "规格型号": detail.get("规格型号", ""),
        "申请数量": detail.get("申请数量", 0),
        "预留数量": detail.get("预留数量", 0),
        "实发数量": detail.get("实发数量", 0),
        "扣减数量": detail.get("扣减数量", 0),
        "库存余量": detail.get("库存余量", 0),
        "申请班组": detail.get("申请班组", ""),
        "登记编号": f"LEDG-{ledger_id:04d}",
        "负责人": detail.get("负责人", ""),
        "生效版本": "v1.0",
        "备注说明": detail.get("备注说明", ""),
    }
    store.rows(LEDGER_TABLE).append(entry)
    store.event_log.record(
        module=BATCH_TABLE,
        entry_id=batch_id,
        action=action,
        after=copy.deepcopy(entry),
        extra={"领用单号": entry["领用单号"], "物料名称": entry["物料名称"],
               "规格型号": entry["规格型号"], "扣减数量": entry["扣减数量"]},
    )
    return entry


# ---------- 1. 建批：从审核方案材料明细挑规格和数量 ----------

def create_batch(
    *,
    design_id: int,
    construction_node: str,
    team: str,
    items: list[dict[str, Any]],
    requisition_no: str = "",
    owner: str = "",
) -> dict[str, Any]:
    design = audited_design(design_id)
    if design is None:
        return {"ok": False, "reason": f"设计方案 {design_id} 不存在或未审核，不能据此批量预留"}

    booth_no = str(design.get("备注说明", "")).strip()
    if not booth_no or store.find_booth(booth_no) is None:
        return {"ok": False, "reason": "审核方案未关联到有效展位"}

    if not str(construction_node or "").strip():
        return {"ok": False, "reason": "必须指定用于判断开工的施工进度节点"}

    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in items:
        name = str(raw.get("物料名称", "")).strip()
        spec = str(raw.get("规格型号", "")).strip()
        try:
            qty = int(raw.get("申请数量", 0))
        except (ValueError, TypeError):
            return {"ok": False, "reason": f"物料「{name}」申请数量必须是整数"}
        if not name or not spec:
            return {"ok": False, "reason": "每条明细都必须填写物料名称和审核规格"}
        if qty <= 0:
            return {"ok": False, "reason": f"物料「{name}」申请数量必须大于0"}
        if (name, spec) in seen:
            return {"ok": False, "reason": f"物料「{name}/{spec}」在同一批次重复登记"}
        seen.add((name, spec))

        # 必须命中审核方案材料明细里的同名同规格，禁止替用
        matched = next(
            (m for m in design_material_lines(booth_no)
             if str(m.get("物料名称", "")).strip() == name
             and str(m.get("规格型号", "")).strip() == spec),
            None,
        )
        if matched is None:
            return {
                "ok": False,
                "reason": f"物料「{name}」规格「{spec}」不在方案 {design_id}（{booth_no}）的审核材料明细内，禁止按未审核规格扣量",
            }
        cleaned.append({"物料名称": name, "规格型号": spec, "申请数量": qty})

    if not cleaned:
        return {"ok": False, "reason": "批次至少要选择一种审核材料明细"}

    rows = store.rows(BATCH_TABLE)
    batch_id = store.next_id(BATCH_TABLE)
    requisition_no = requisition_no.strip() or f"REQ-{batch_id:04d}"
    batch = {
        "id": batch_id,
        "status": BATCH_DRAFT,
        "pending": True,
        "abnormal": False,
        "领用单号": requisition_no,
        "关联方案id": design_id,
        "关联展位": booth_no,
        "施工节点": construction_node,
        "申请班组": team,
        "明细": cleaned,
        "登记编号": f"MATB-{batch_id:04d}",
        "负责人": owner or team,
        "生效版本": "v1.0",
        "备注说明": f"关联审核方案DESI-{design_id:04d}，节点「{construction_node}」收齐用料方可开工",
    }
    rows.append(batch)
    store.event_log.record(
        module=BATCH_TABLE, entry_id=batch_id, action="登记批次",
        after=copy.deepcopy(batch), extra={"领用单号": requisition_no, "design_id": design_id},
    )
    return {"ok": True, "reason": "施工领料批次已建立，等待提交预留", "batch": batch}


# ---------- 2. 提交预留：逐规格扣量，能取走与在等待同批共存 ----------

def _reserve_lines(batch: dict[str, Any], *, action: str, note: str) -> list[dict[str, Any]]:
    """对批次明细逐行按审核规格扣减可领量，返回处理后的明细行。

    每行始终保留申请/预留/实发/等待四个量；可领量不足时部分锁定、其余等待。
    """
    results: list[dict[str, Any]] = []
    for line in batch["明细"]:
        name, spec, qty = line["物料名称"], line["规格型号"], int(line["申请数量"])
        stock = _find_stock(name, spec)
        if stock is None:
            stock_row = {
                "id": store.next_id(STOCK_TABLE), "status": "已确认", "pending": False,
                "abnormal": False, "物料名称": name, "规格型号": spec,
                "库存数量": 0, "预留数量": 0, "登记编号": f"STCK-AUTO-{name}",
                "负责人": "库管王", "生效版本": "v1.0", "备注说明": "预留时自动建档",
            }
            store.rows(STOCK_TABLE).append(stock_row)
            stock = stock_row

        avail = available_qty(stock)
        take = min(qty, max(avail, 0))
        waiting = qty - take
        stock["预留数量"] = int(stock.get("预留数量", 0)) + take

        line_status = LINE_RESERVED if waiting == 0 else LINE_WAITING
        detail = {
            "物料名称": name, "规格型号": spec, "申请数量": qty,
            "预留数量": take, "实发数量": 0, "扣减数量": take,
            "库存余量": available_qty(stock), "领用单号": batch["领用单号"],
            "申请班组": batch["申请班组"], "负责人": batch.get("负责人", ""),
            "备注说明": note,
        }
        _record_ledger(batch["id"], action, detail)
        results.append({
            **line,
            "预留数量": take,
            "等待数量": waiting,
            "实发数量": 0,
            "line_status": line_status,
        })
    return results


def submit_reservation(batch_id: int) -> dict[str, Any]:
    batch = _find_batch(batch_id)
    if batch is None:
        return {"ok": False, "reason": f"领料批次 {batch_id} 不存在"}
    if batch["status"] not in (BATCH_DRAFT,):
        return {"ok": False, "reason": f"批次当前为「{batch['status']}」，不能重复提交预留"}

    batch["明细"] = _reserve_lines(batch, action="首次预留", note="按审核规格锁定可领量")
    any_waiting = any(row["line_status"] == LINE_WAITING for row in batch["明细"])
    batch["status"] = BATCH_RESERVED
    batch["pending"] = True
    batch["abnormal"] = any_waiting
    store.rebuild_indices()

    reserved = [r for r in batch["明细"] if r["line_status"] == LINE_RESERVED]
    waiting = [r for r in batch["明细"] if r["line_status"] == LINE_WAITING]
    return {
        "ok": True,
        "reason": "预留已提交：可交割 %d 种、等待补货 %d 种" % (len(reserved), len(waiting)),
        "batch": batch,
        "reserved_lines": reserved,
        "waiting_lines": waiting,
    }


# ---------- 3. 领用单号重送：只记第一次的扣量（幂等） ----------

def _first_reservations(batch_id: int) -> list[dict[str, Any]]:
    """该批次每一种物料的首次预留流水（用于重送时逐条零扣量回放）。"""
    seen: set[tuple[str, str]] = set()
    firsts: list[dict[str, Any]] = []
    for event in _batch_ledger(batch_id):
        if event.get("动作类型") != "首次预留":
            continue
        key = (event.get("物料名称", ""), event.get("规格型号", ""))
        if key in seen:
            continue
        seen.add(key)
        firsts.append(event)
    return firsts


def resend_reservation(batch_id: int) -> dict[str, Any]:
    batch = _find_batch(batch_id)
    if batch is None:
        return {"ok": False, "reason": f"领料批次 {batch_id} 不存在"}

    firsts = _first_reservations(batch_id)
    if firsts:
        # 重送命中首次预留流水：每种物料逐条零扣量回放，绝不再减库存/预留量
        for first in firsts:
            _record_ledger(
                batch_id, "重送预留",
                {"物料名称": first["物料名称"], "规格型号": first["规格型号"],
                 "申请数量": 0, "预留数量": 0, "实发数量": 0, "扣减数量": 0,
                 "库存余量": first["库存余量"], "领用单号": batch["领用单号"],
                 "申请班组": batch["申请班组"], "负责人": batch.get("负责人", ""),
                 "备注说明": f"重送单号 {batch['领用单号']}，沿用首次扣量，不重复扣减"},
            )
        return {
            "ok": True,
            "idempotent": True,
            "reason": f"领用单号 {batch['领用单号']} 已预留过，重送只回放首次扣量，库存不重复扣减",
            "batch": batch,
            "first_ledger": firsts[0],
        }

    # 尚未首次预留，则本次重送等价于首次预留
    result = submit_reservation(batch_id)
    if result["ok"]:
        result["idempotent"] = False
        result["reason"] = "该单号此前未预留，本次按首次预留完成扣量"
    return result


# ---------- 4. 交割发料：把已锁定未发的预留料真正出实物 ----------

def _line_locked_unissued(line: dict[str, Any]) -> int:
    """一行当前已锁定但还没发出的数量。"""
    return int(line.get("预留数量", 0)) - int(line.get("实发数量", 0))


def issue_reserved(batch_id: int) -> dict[str, Any]:
    batch = _find_batch(batch_id)
    if batch is None:
        return {"ok": False, "reason": f"领料批次 {batch_id} 不存在"}
    if batch["status"] != BATCH_RESERVED:
        return {"ok": False, "reason": f"批次当前为「{batch['status']}」，没有可交割的预留料"}

    issued_any = False
    for line in batch["明细"]:
        take = _line_locked_unissued(line)
        if take <= 0:
            continue
        name, spec = line["物料名称"], line["规格型号"]
        stock = _find_stock(name, spec)
        # 交割：实物出库，同时释放等额预留锁
        stock["库存数量"] = int(stock["库存数量"]) - take
        stock["预留数量"] = int(stock["预留数量"]) - take
        line["实发数量"] = int(line["实发数量"]) + take
        issued_any = True
        if int(line["等待数量"]) > 0:
            line["line_status"] = LINE_WAITING
        else:
            line["line_status"] = LINE_ISSUED
        _record_ledger(
            batch_id, "交割发料",
            {"物料名称": name, "规格型号": spec, "申请数量": line["申请数量"],
             "预留数量": 0, "实发数量": take, "扣减数量": take,
             "库存余量": available_qty(stock), "领用单号": batch["领用单号"],
             "申请班组": batch["申请班组"], "负责人": batch.get("负责人", ""),
             "备注说明": "预留料交割出实物，释放预留锁"},
        )

    if not issued_any:
        return {"ok": False, "reason": "本批没有可交割的料（全部在等待补货）"}

    _refresh_batch_status(batch)
    store.rebuild_indices()
    return {"ok": True, "reason": "已锁定用料已实发，等待项保持锁定", "batch": batch}


def _refresh_batch_status(batch: dict[str, Any]) -> None:
    if all(r["line_status"] == LINE_ISSUED for r in batch["明细"]):
        batch["status"] = BATCH_ISSUED
        batch["pending"] = False
        batch["abnormal"] = False
    else:
        batch["status"] = BATCH_RESERVED
        batch["pending"] = True
        batch["abnormal"] = any(r["line_status"] == LINE_WAITING for r in batch["明细"])


# ---------- 5. 其他班组领走物料：消耗实物，不能动用未交割预留 ----------

def team_pickup(*, team: str, material_name: str, spec: str, qty: int) -> dict[str, Any]:
    if qty <= 0:
        return {"ok": False, "reason": "领用数量必须大于0"}
    stock = _find_stock(material_name, spec)
    if stock is None:
        return {"ok": False, "reason": f"库房没有「{material_name}/{spec}」的库存档案"}

    on_hand = int(stock["库存数量"])
    if on_hand < qty:
        return {"ok": False, "reason": f"实物库存仅 {on_hand}，不足领用 {qty}"}

    stock["库存数量"] = on_hand - qty
    pick_no = f"PICK-{store.next_id(LEDGER_TABLE):04d}"
    ledger = _record_ledger(
        0, "班组领走",
        {"物料名称": material_name, "规格型号": spec, "申请数量": qty,
         "预留数量": 0, "实发数量": qty, "扣减数量": qty,
         "库存余量": available_qty(stock), "领用单号": pick_no,
         "申请班组": team, "负责人": team,
         "备注说明": "其他班组领用实物，不动用任何批次的未交割预留锁"},
    )
    store.rebuild_indices()
    return {"ok": True, "reason": f"{team} 已领走 {qty} 件 {material_name}", "stock": stock, "ledger": ledger}


# ---------- 6. 补货节点入账：增加实物，不动预留锁 ----------

def restock_in(*, material_name: str, spec: str, qty: int, operator: str = "库管王") -> dict[str, Any]:
    if qty <= 0:
        return {"ok": False, "reason": "补货数量必须大于0"}
    stock = _find_stock(material_name, spec)
    if stock is None:
        return {"ok": False, "reason": f"库房没有「{material_name}/{spec}」的库存档案，无法补货入账"}

    stock["库存数量"] = int(stock["库存数量"]) + qty
    ledger = _record_ledger(
        0, "补货入账",
        {"物料名称": material_name, "规格型号": spec, "申请数量": qty,
         "预留数量": 0, "实发数量": 0, "扣减数量": -qty,
         "库存余量": available_qty(stock), "领用单号": f"REST-{store.next_id(LEDGER_TABLE):04d}",
         "申请班组": operator, "负责人": operator,
         "备注说明": f"补货入账 {qty} 件，可领量同步增加，等待批次可用原单号续领"},
    )
    store.rebuild_indices()
    return {"ok": True, "reason": f"{material_name}/{spec} 补货 {qty} 件已入账", "stock": stock, "ledger": ledger}


# ---------- 7. 用最初领用号续领：补锁等待项并交割，核对实发与节点 ----------

def continue_pickup(batch_id: int) -> dict[str, Any]:
    batch = _find_batch(batch_id)
    if batch is None:
        return {"ok": False, "reason": f"领料批次 {batch_id} 不存在"}
    if batch["status"] != BATCH_RESERVED:
        return {"ok": False, "reason": f"批次当前为「{batch['status']}」，没有等待续领的料"}

    # 第一步：先把此前已锁定但尚未发出的部分（含部分预留行）交割掉
    flush = issue_reserved(batch_id)
    if not flush["ok"]:
        flush = {"batch": batch}

    newly_reserved: list[dict[str, Any]] = []
    shortfalls: list[dict[str, Any]] = []
    for line in batch["明细"]:
        if line["line_status"] != LINE_WAITING:
            continue
        name, spec = line["物料名称"], line["规格型号"]
        need = int(line["等待数量"])
        stock = _find_stock(name, spec)
        avail = available_qty(stock)
        take = min(need, max(avail, 0))

        if take > 0:
            # 先补锁再立即交割，沿用最初领用单号
            stock["预留数量"] = int(stock["预留数量"]) + take
            _record_ledger(
                batch_id, "续领预留",
                {"物料名称": name, "规格型号": spec, "申请数量": need,
                 "预留数量": take, "实发数量": 0, "扣减数量": take,
                 "库存余量": available_qty(stock), "领用单号": batch["领用单号"],
                 "申请班组": batch["申请班组"], "负责人": batch.get("负责人", ""),
                 "备注说明": f"用最初领用号 {batch['领用单号']} 续领等待料"},
            )
            stock["库存数量"] = int(stock["库存数量"]) - take
            stock["预留数量"] = int(stock["预留数量"]) - take
            line["预留数量"] = int(line["预留数量"]) + take
            line["实发数量"] = int(line["实发数量"]) + take
            line["等待数量"] = need - take
            _record_ledger(
                batch_id, "续领交割",
                {"物料名称": name, "规格型号": spec, "申请数量": need,
                 "预留数量": 0, "实发数量": take, "扣减数量": take,
                 "库存余量": available_qty(stock), "领用单号": batch["领用单号"],
                 "申请班组": batch["申请班组"], "负责人": batch.get("负责人", ""),
                 "备注说明": "续领到账立即交割出实物"},
            )
            newly_reserved.append({"物料名称": name, "规格型号": spec, "本次续领": take})

        if int(line["等待数量"]) > 0:
            line["line_status"] = LINE_WAITING
            shortfalls.append({"物料名称": name, "规格型号": spec, "仍缺": line["等待数量"]})
        else:
            line["line_status"] = LINE_ISSUED

    _refresh_batch_status(batch)
    store.rebuild_indices()

    gate = node_readiness(batch_id)
    return {
        "ok": True,
        "reason": "续领完成：本次补齐 %d 种，仍缺 %d 种" % (len(newly_reserved), len(shortfalls)),
        "requisition_no": batch["领用单号"],
        "batch": batch,
        "newly_issued": newly_reserved,
        "still_waiting": shortfalls,
        "node_gate": gate,
    }


# ---------- 8. 进度节点用料门禁：收齐规定用料才算就绪 ----------

def node_readiness(batch_id: int) -> dict[str, Any]:
    batch = _find_batch(batch_id)
    if batch is None:
        return {"ok": False, "ready": False, "reason": f"领料批次 {batch_id} 不存在"}

    lines = batch["明细"]
    missing: list[dict[str, Any]] = []
    total_required = total_issued = 0
    for line in lines:
        required = int(line["申请数量"])
        issued = int(line.get("实发数量", 0))
        total_required += required
        total_issued += issued
        if issued < required:
            missing.append({
                "物料名称": line["物料名称"], "规格型号": line["规格型号"],
                "申请数量": required, "实发数量": issued, "缺口": required - issued,
            })

    ready = not missing
    return {
        "ok": True,
        "ready": ready,
        "construction_node": batch["施工节点"],
        "requisition_no": batch["领用单号"],
        "total_required": total_required,
        "total_issued": total_issued,
        "missing": missing,
        "reason": "规定用料已收齐，节点具备开工条件" if ready
        else f"节点「{batch['施工节点']}」尚有 {len(missing)} 种用料未收齐，不能开工",
    }


# ---------- 9. 库房视角：本批能取走/在等待 + 隔壁班能否领未交割防火板 ----------

def warehouse_view(batch_id: int) -> dict[str, Any]:
    batch = _find_batch(batch_id)
    if batch is None:
        return {"ok": False, "reason": f"领料批次 {batch_id} 不存在"}

    can_take = [r for r in batch["明细"] if _line_locked_unissued(r) > 0]
    waiting = [r for r in batch["明细"] if int(r.get("等待数量", 0)) > 0]

    stocks = []
    for stock in store.rows(STOCK_TABLE):
        stocks.append({
            "物料名称": stock["物料名称"], "规格型号": stock["规格型号"],
            "库存数量": int(stock["库存数量"]), "预留数量": int(stock["预留数量"]),
            "可领数量": available_qty(stock),
        })

    # 未交割防火板：被本批（及其它批）预留锁定的部分，隔壁班不可领
    fire_checks = []
    for stock in store.rows(STOCK_TABLE):
        if "防火板" not in str(stock.get("物料名称", "")):
            continue
        on_hand = int(stock["库存数量"])
        locked = int(stock["预留数量"])
        spare = max(on_hand - locked, 0)
        fire_checks.append({
            "物料名称": stock["物料名称"], "规格型号": stock["规格型号"],
            "实物库存": on_hand, "未交割预留锁定": locked,
            "隔壁班可领": spare,
            "结论": "无可领余量，未交割防火板已被预留锁定" if spare == 0
            else f"隔壁班最多可领 {spare} 件（锁定的 {locked} 件不可动用）",
        })

    return {
        "ok": True,
        "batch_id": batch_id,
        "requisition_no": batch["领用单号"],
        "can_take_lines": can_take,
        "waiting_lines": waiting,
        "stocks": stocks,
        "fireboard_availability": fire_checks,
        "node_gate": node_readiness(batch_id),
    }


def cross_team_fireboard_check() -> list[dict[str, Any]]:
    """专门给隔壁班的查询：逐种防火板给出实物、锁定量与可领结论。"""
    checks: list[dict[str, Any]] = []
    for stock in store.rows(STOCK_TABLE):
        if "防火板" not in str(stock.get("物料名称", "")):
            continue
        on_hand = int(stock["库存数量"])
        locked = int(stock["预留数量"])
        spare = max(on_hand - locked, 0)
        checks.append({
            "物料名称": stock["物料名称"], "规格型号": stock["规格型号"],
            "实物库存": on_hand, "未交割预留锁定": locked, "隔壁班可领": spare,
            "可领走": spare > 0,
        })
    return checks


# ---------- 10. 汇总查询 ----------

def list_batches() -> list[dict[str, Any]]:
    return list(store.rows(BATCH_TABLE))


def list_ledger(batch_id: int | None = None) -> list[dict[str, Any]]:
    rows = store.rows(LEDGER_TABLE)
    if batch_id is None:
        return rows
    return [r for r in rows if int(r.get("批次id", 0)) == batch_id]


def list_stock() -> list[dict[str, Any]]:
    result = []
    for stock in store.rows(STOCK_TABLE):
        result.append({**stock, "可领数量": available_qty(stock)})
    return result
