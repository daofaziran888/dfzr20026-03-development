"""领件申请（同一维保计划只提交一次按可供情况领件）领域服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class PickRequestService(BaseModuleService):
    MODULE = "pickrequest"
    ENTITY = "领件申请"
    OPERATION_TERM = "撤销申请"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "申请单号", "凭据号", "计划ID", "电梯编号", "班组", "领用人",
        "领用方式", "申请数量合计", "已领数量合计", "提交时间", "备注",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已提交", "部分领取", "已齐件", "已取消"]
    ACTION_RULES = {"撤销申请": "已取消"}
    NEGATIVE_ACTIONS = ["撤销申请"]
