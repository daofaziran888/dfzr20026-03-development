"""配件退回记录：已领走部件凭退回记录重新计入可领。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class PartReturnService(BaseModuleService):
    MODULE = "partreturn"
    ENTITY = "退回记录"
    OPERATION_TERM = "登记退回"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "退回单号", "凭据号", "记录ID", "计划ID", "退回人",
        "退回时间", "原因", "数量合计", "备注",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已退回"]
    ACTION_RULES = {}
    NEGATIVE_ACTIONS = []
