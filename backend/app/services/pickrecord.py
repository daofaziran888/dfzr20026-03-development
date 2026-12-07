"""维保实际领件记录（领件凭据）领域服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class PickRecordService(BaseModuleService):
    MODULE = "pickrecord"
    ENTITY = "领件记录"
    OPERATION_TERM = "登记退回"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "凭据号", "领取凭据号", "申请单号", "申请凭据号", "计划ID",
        "班组", "领用人", "领取方式", "领取时间", "数量合计", "备注",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已领出", "已退回"]
    ACTION_RULES = {"登记退回": "已退回"}
    NEGATIVE_ACTIONS = []
