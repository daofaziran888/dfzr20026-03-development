"""可领清单模块服务：把领件视图的逐规格结果作为通用资源列表输出。

存储仍以 ``part`` 配件记录为基础，列表项附带在库/预留/可领核算字段；
富视图（按机型分组、关联单据）见 ``app.pick_feature`` 的 /api/pick 路由。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.picking import build_pick_view


class PickListService(BaseModuleService):
    MODULE = "part"
    ENTITY = "可领清单"
    OPERATION_TERM = "核验清单"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "配件名称", "规格型号", "适用机型", "在库数量", "预留数量",
        "可领数量", "plan_id", "model",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {}
    NEGATIVE_ACTIONS = []

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        filters = filters or {}
        view = build_pick_view(
            plan_id=filters.get("plan_id") or None,
            model=filters.get("model") or filters.get("适用机型") or None,
            keyword=keyword,
        )
        items = view["items"]
        if filters.get("适用机型"):
            needle = filters["适用机型"].casefold()
            items = [
                item for item in items
                if needle in str(item.get("适用机型", "")).casefold()
            ]
        if status:
            items = [item for item in items if item.get("status") == status]
        total = len(items)
        start = (page - 1) * size
        return items[start:start + size], total
