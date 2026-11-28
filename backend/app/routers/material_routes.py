"""批量物料预留路由：建批、预留、重送、交割、补货、续领、节点门禁与库房视角。

通用列表/导出仍走 /api/material_batch 资源路由；这里只暴露带领域语义的写操作和专项查询。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services import material_reserve as engine

router = APIRouter(prefix="/api/material-reserve", tags=["批量物料预留"])


class BatchItem(BaseModel):
    物料名称: str
    规格型号: str
    申请数量: int


class CreateBatchPayload(BaseModel):
    design_id: int
    construction_node: str
    team: str
    items: list[BatchItem] = Field(default_factory=list)
    requisition_no: str | None = None
    owner: str | None = None


class TeamPickupPayload(BaseModel):
    team: str
    material_name: str
    spec: str
    qty: int


class RestockPayload(BaseModel):
    material_name: str
    spec: str
    qty: int
    operator: str | None = "库管王"


def _unwrap(result: dict[str, Any]) -> dict[str, Any]:
    """统一把引擎失败结果转成带 ok=False 的 200 响应，前端按 message 展示原因。"""
    return result


@router.post("/batches")
def create_batch(payload: CreateBatchPayload) -> dict[str, Any]:
    """木构班从审核方案材料明细挑规格和数量，建立关联方案与开工节点的领料批次。"""
    result = engine.create_batch(
        design_id=payload.design_id,
        construction_node=payload.construction_node,
        team=payload.team,
        items=[item.model_dump() for item in payload.items],
        requisition_no=payload.requisition_no or "",
        owner=payload.owner or "",
    )
    return _unwrap(result)


@router.post("/batches/{batch_id}/reserve")
def submit_reservation(batch_id: int) -> dict[str, Any]:
    """提交预留：防火板/普通板各按审核规格独立扣量，能取走与等待补货同批共存。"""
    return _unwrap(engine.submit_reservation(batch_id))


@router.post("/batches/{batch_id}/resend")
def resend_reservation(batch_id: int) -> dict[str, Any]:
    """同一领用单号重送：只回放第一次扣量，不重复扣减库存（幂等）。"""
    return _unwrap(engine.resend_reservation(batch_id))


@router.post("/batches/{batch_id}/issue")
def issue_reserved(batch_id: int) -> dict[str, Any]:
    """交割发料：把本批可交割的预留料真正出实物，等待项保持锁定。"""
    return _unwrap(engine.issue_reserved(batch_id))


@router.post("/pickup")
def team_pickup(payload: TeamPickupPayload) -> dict[str, Any]:
    """其他班组领走物料：只消耗实物，不能动用任何批次未交割的预留锁。"""
    return _unwrap(engine.team_pickup(
        team=payload.team, material_name=payload.material_name, spec=payload.spec, qty=payload.qty))


@router.post("/restock")
def restock(payload: RestockPayload) -> dict[str, Any]:
    """补货节点入账：增加实物库存，等待批次可用最初领用号续领。"""
    return _unwrap(engine.restock_in(
        material_name=payload.material_name, spec=payload.spec, qty=payload.qty,
        operator=payload.operator or "库管王"))


@router.post("/batches/{batch_id}/continue")
def continue_pickup(batch_id: int) -> dict[str, Any]:
    """用最初领用号续领等待料并交割，返回实发数量与待开工节点核对结论。"""
    return _unwrap(engine.continue_pickup(batch_id))


@router.get("/batches/{batch_id}/node-gate")
def node_gate(batch_id: int) -> dict[str, Any]:
    """进度节点用料门禁：规定用料全部收齐（实发达申请量）才算就绪。"""
    return _unwrap(engine.node_readiness(batch_id))


@router.get("/batches/{batch_id}/warehouse-view")
def warehouse_view(batch_id: int) -> dict[str, Any]:
    """库房视角：本批能取走/在等待的料，以及隔壁班能否领走未交割防火板。"""
    return _unwrap(engine.warehouse_view(batch_id))


@router.get("/fireboard/cross-team")
def cross_team_fireboard() -> dict[str, Any]:
    """隔壁班专项查询：逐种防火板给出实物、锁定量与可领量。"""
    rows = engine.cross_team_fireboard_check()
    return {"ok": True, "items": rows, "count": len(rows)}


@router.get("/stocks")
def stocks() -> dict[str, Any]:
    """库房库存：实物、预留锁定与可领量。"""
    rows = engine.list_stock()
    return {"ok": True, "items": rows, "count": len(rows)}


@router.get("/ledger")
def ledger(batch_id: int | None = None) -> dict[str, Any]:
    """扣量流水：可按批次过滤，重送只记首次扣量在此可审计。"""
    rows = engine.list_ledger(batch_id)
    return {"ok": True, "items": rows, "count": len(rows)}
