"""班组开工登记领域服务，关联维保计划与领件凭据。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class WorkStartService(BaseModuleService):
    MODULE = "workstart"
    ENTITY = "开工登记"
    OPERATION_TERM = "登记开工"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "开工单号", "计划ID", "电梯编号", "班组", "负责人",
        "开工时间", "领件凭据", "备注",
    ]
    REQUIRED_FIELDS = ["计划ID"]
    STATUS_ORDER = ["已登记"]
    ACTION_RULES = {}
    NEGATIVE_ACTIONS = []
