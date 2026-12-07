"""维保计划领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

「提交维保计划」（待确认 -> 已确认）是班组办理的齐件确认动作：必须存在覆盖计划
所需规格与数量的实际领件凭据（退回数量已扣减）。缺件时动作被拒绝，计划维持
「待确认」，班组可继续补领后再次提交。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class PlanService(BaseModuleService):
    MODULE = "plan"
    ENTITY = "维保计划"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["电梯编号", "维保类型", "计划日期", "维保单位", "维保人员", "预计工时", "状态"]
    REQUIRED_FIELDS = ["电梯编号", "维保类型", "计划日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交维保计划": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _run_action(
        self, entry_id: int, action: str
    ) -> tuple[dict[str, Any] | None, str]:
        if action == "提交维保计划":
            # 延迟导入，避免服务注册表与领件领域之间的导入环。
            from app.services.picking import plan_coverage

            coverage = plan_coverage(entry_id)
            if not coverage["齐件"]:
                gaps = "；".join(
                    f"{line['配件名称']} {line['规格型号']}（{line['适用机型']}）缺 {line['缺口数量']}"
                    for line in coverage["requirements"]
                    if line["缺口数量"] > 0
                )
                return (
                    None,
                    f"领件凭据未覆盖所需规格和数量（{gaps}），维保计划维持待确认，"
                    "请班组继续补领并取得齐件凭据后再提交",
                )
        return super()._run_action(entry_id, action)
