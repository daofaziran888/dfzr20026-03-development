"""配件预留记录领域服务；可领量核算与撤销恢复在领件工作流中实现。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class ReservationService(BaseModuleService):
    MODULE = "reservation"
    ENTITY = "预留记录"
    OPERATION_TERM = "撤销预留"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "预留单号", "来源类型", "来源单号", "计划ID", "part_id",
        "配件名称", "规格型号", "适用机型", "预留数量", "已领数量",
        "预留时间", "经办人", "备注",
    ]
    REQUIRED_FIELDS = ["配件名称", "规格型号", "适用机型", "预留数量"]
    STATUS_ORDER = ["预留中", "部分领取", "已领取", "已撤销"]
    ACTION_RULES = {"撤销预留": "已撤销", "确认领取": "已领取"}
    NEGATIVE_ACTIONS = ["撤销预留"]
