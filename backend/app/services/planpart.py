"""计划用料（维保计划所需配件规格与数量）领域服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class PlanPartService(BaseModuleService):
    MODULE = "planpart"
    ENTITY = "计划用料"
    OPERATION_TERM = "确认用料"
    ACTION_HOLD = None
    LIST_FIELDS = ["计划ID", "电梯编号", "配件名称", "规格型号", "适用机型", "需求数量", "备注"]
    REQUIRED_FIELDS = ["计划ID", "配件名称", "规格型号", "适用机型", "需求数量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "确认用料": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
