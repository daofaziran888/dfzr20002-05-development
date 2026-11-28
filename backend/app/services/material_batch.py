"""施工领料批次领域服务：把批量物料预留引擎接入通用资源路由的列表/导出/动作骨架。

批次的真实业务动作（提交预留、重送、交割、续领）全部落在 material_reserve 引擎，
这里只负责元数据声明与动作分派，保证 /api/material_batch 与其它模块同一套资源约定。
"""
from __future__ import annotations

from typing import Any

from app.services import material_reserve as engine
from app.services.base import BaseModuleService
from app.store import store


class MaterialBatchService(BaseModuleService):
    MODULE = engine.BATCH_TABLE
    ENTITY = "施工领料批次"
    OPERATION_TERM = "批量预留"
    LIST_FIELDS = [
        "领用单号", "关联方案id", "关联展位", "施工节点", "申请班组",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联方案id", "施工节点", "申请班组"]
    STATUS_ORDER = [
        engine.BATCH_DRAFT, engine.BATCH_RESERVED, engine.BATCH_ISSUED, engine.BATCH_WITHDRAWN,
    ]
    ACTION_RULES = {
        "提交预留": engine.BATCH_RESERVED,
        "重送预留": engine.BATCH_RESERVED,
        "交割发料": engine.BATCH_ISSUED,
        "续领到货": engine.BATCH_RESERVED,
    }
    NEGATIVE_ACTIONS: list[str] = []
    # 不挂 design/material 快照，避免 design↔material 的 domain_snapshot 递归
    RELATED_MODULES: list[str] = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 批次必须带材料明细并关联审核方案/进度节点，扁平通用表单无法表达，
        # 统一引导到 POST /api/material-reserve/batches 专用建批端点。
        return None, ["施工领料批次请通过「批量预留」工作台的专用建批接口提交（需含审核方案与材料明细）"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "提交预留":
            result = engine.submit_reservation(entry_id)
        elif action == "重送预留":
            result = engine.resend_reservation(entry_id)
        elif action == "交割发料":
            result = engine.issue_reserved(entry_id)
        elif action == "续领到货":
            result = engine.continue_pickup(entry_id)
        else:
            return None, f"动作「{action}」不属于{self.ENTITY}可执行范围"
        if not result.get("ok"):
            return None, result.get("reason", "操作失败")
        return result["batch"], result.get("reason", "操作完成")

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        batches = store.rows(self.MODULE)
        base["batch_count"] = len(batches)
        base["waiting_batch_count"] = sum(1 for b in batches if b.get("abnormal"))
        base["issued_batch_count"] = sum(1 for b in batches if b.get("status") == engine.BATCH_ISSUED)
        base["stocks"] = engine.list_stock()
        return base
