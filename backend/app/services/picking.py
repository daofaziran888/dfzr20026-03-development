"""领件领域：可领清单核算、领件申请幂等、正式领件、退回、预留撤销与计划齐件核验。

库存口径（同一规格以「配件名称 + 规格型号 + 适用机型」为唯一键，同名不同规格分别核算）：

- 在库数量：``part.现有数量``，正式领件扣减、退回登记回补。
- 预留数量：状态为「预留中/部分领取」的预留单未领取余量之和。
- 可领数量 = 在库数量 - 预留数量。
- 齐件凭据：``pickrecord`` 实际领件记录的明细数量，扣减同计划 ``partreturn`` 退回数量。

跨模块写入（配件库存、预留、申请、凭据、退回、开工、审计）在同一个 sqlite 事务内完成。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from uuid import uuid4

from app.store import store

M_PART = "part"
M_PLAN = "plan"
M_PLANPART = "planpart"
M_RESERVATION = "reservation"
M_REQUEST = "pickrequest"
M_RECORD = "pickrecord"
M_RETURN = "partreturn"
M_WORKSTART = "workstart"
M_AUDIT = "audit"

MODE_AVAILABLE = "按可供情况"
MODE_RESERVE = "事先预留"
MODE_COUNTER = "柜台即办"
PICK_MODES = (MODE_AVAILABLE, MODE_RESERVE, MODE_COUNTER)

RES_ACTIVE = ("预留中", "部分领取")
RES_CANCELLED = "已撤销"
RES_FULFILLED = "已领取"


class PickError(Exception):
    """业务规则错误，路由层映射为对应 HTTP 状态码。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def compact_ts() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S")


def qty(value: Any) -> int:
    """把表单里的字符串/数字数量安全转成非负整数。"""
    if value is None or value == "":
        return 0
    try:
        return max(0, int(float(str(value).strip())))
    except (TypeError, ValueError):
        return 0


def spec_key(name: Any, spec: Any, model: Any) -> tuple[str, str, str]:
    return (
        str(name or "").strip(),
        str(spec or "").strip(),
        str(model or "").strip(),
    )


def line_key(line: dict[str, Any]) -> tuple[str, str, str]:
    return spec_key(
        line.get("配件名称") or line.get("name"),
        line.get("规格型号") or line.get("spec"),
        line.get("适用机型") or line.get("model"),
    )


def merge_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按规格键合并明细数量，保留首个明细的展示字段与 part_id。"""
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    order: list[tuple[str, str, str]] = []
    for line in lines:
        key = line_key(line)
        amount = qty(line.get("数量", line.get("需求数量", line.get("预留数量", 0))))
        if amount <= 0:
            continue
        if key not in merged:
            order.append(key)
            merged[key] = {
                "part_id": line.get("part_id") or line.get("配件ID"),
                "配件名称": key[0],
                "规格型号": key[1],
                "适用机型": key[2],
                "数量": 0,
            }
        merged[key]["数量"] += amount
        if not merged[key].get("part_id") and (line.get("part_id") or line.get("配件ID")):
            merged[key]["part_id"] = line.get("part_id") or line.get("配件ID")
    return [merged[key] for key in order]


@contextmanager
def workbench_tx():
    conn = sqlite3.connect(store.path, timeout=10)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def load_rows(conn: sqlite3.Connection, module: str) -> list[dict[str, Any]]:
    row = conn.execute(
        "SELECT records FROM modules WHERE name=?", (module,)
    ).fetchone()
    return json.loads(row[0]) if row else []


def save_rows(conn: sqlite3.Connection, module: str, rows: list[dict[str, Any]]) -> None:
    conn.execute(
        "UPDATE modules SET records=? WHERE name=?",
        (json.dumps(rows, ensure_ascii=False), module),
    )


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1


def find_row(rows: list[dict[str, Any]], entry_id: Any) -> dict[str, Any] | None:
    try:
        target = int(entry_id)
    except (TypeError, ValueError):
        target = entry_id
    return next((row for row in rows if row.get("id") == target), None)


def audit_append(
    audit_rows: list[dict[str, Any]],
    *,
    action: str,
    target: str,
    detail: str,
    operator: str = "",
    result: str = "成功",
) -> None:
    audit_rows.append(
        {
            "id": next_id(audit_rows),
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "操作时间": now_text(),
            "操作端": "领件视图",
            "操作类型": action,
            "操作对象": target,
            "详情": detail,
            "操作人": operator or "班组",
            "结果": result,
        }
    )


# --------------------------------------------------------------------------- #
# 只读核算
# --------------------------------------------------------------------------- #

def _reservation_remaining(row: dict[str, Any]) -> int:
    if row.get("status") in RES_ACTIVE:
        return max(0, qty(row.get("预留数量")) - qty(row.get("已领数量")))
    return 0


def reservation_totals(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], int]:
    totals: dict[tuple[str, str, str], int] = {}
    for row in rows:
        remaining = _reservation_remaining(row)
        if remaining:
            key = spec_key(
                row.get("配件名称"), row.get("规格型号"), row.get("适用机型")
            )
            totals[key] = totals.get(key, 0) + remaining
    return totals


def line_totals(
    rows: list[dict[str, Any]],
    *,
    line_field: str = "lines",
    qty_keys: tuple[str, ...] = ("数量",),
    plan_id: Any = None,
    credential: str | None = None,
) -> dict[tuple[str, str, str], int]:
    """汇总单据嵌套明细中的数量，可按计划/凭据过滤。"""
    totals: dict[tuple[str, str, str], int] = {}
    for row in rows:
        if plan_id is not None and str(row.get("计划ID", "")) != str(plan_id):
            continue
        if credential is not None and row.get("凭据号") != credential:
            continue
        for line in row.get(line_field) or []:
            amount = 0
            for key in qty_keys:
                if line.get(key) is not None:
                    amount = qty(line.get(key))
                    break
            if amount <= 0:
                continue
            key = line_key(line)
            totals[key] = totals.get(key, 0) + amount
    return totals


def plan_requirement_rows(plan_id: Any) -> list[dict[str, Any]]:
    """计划所需规格与数量。

    以 ``planpart`` 计划用料模块为权威来源；该计划没有用料登记时，
    回退读取计划行内嵌的「所需配件」清单（兼容其他录入方式）。
    同一规格的多行数量合并，同名不同规格保持独立键。
    """
    raw_requirements: list[dict[str, Any]] = []
    part_rows = [
        row
        for row in store.rows(M_PLANPART)
        if str(row.get("计划ID", "")) == str(plan_id)
        and row.get("status") != "已撤回"
    ]
    if part_rows:
        for row in part_rows:
            raw_requirements.append(
                {
                    "来源": "计划用料",
                    "配件名称": row.get("配件名称", ""),
                    "规格型号": row.get("规格型号", ""),
                    "适用机型": row.get("适用机型", ""),
                    "需求数量": qty(row.get("需求数量")),
                    "part_id": row.get("part_id"),
                    "备注": row.get("备注", ""),
                }
            )
    else:
        plan = store.find(M_PLAN, plan_id)
        if plan:
            embedded = (
                plan.get("所需配件")
                or plan.get("requirements")
                or plan.get("lines")
            )
            if isinstance(embedded, list):
                for line in embedded:
                    if isinstance(line, dict):
                        raw_requirements.append(
                            {
                                "来源": "计划档案",
                                "配件名称": line.get("配件名称") or line.get("name", ""),
                                "规格型号": line.get("规格型号") or line.get("spec", ""),
                                "适用机型": line.get("适用机型") or line.get("model", ""),
                                "需求数量": qty(
                                    line.get(
                                        "需求数量",
                                        line.get("数量", line.get("qty", 0)),
                                    )
                                ),
                                "part_id": line.get("part_id"),
                                "备注": line.get("备注", ""),
                            }
                        )
    merged = merge_lines(
        [
            {
                "配件名称": req["配件名称"],
                "规格型号": req["规格型号"],
                "适用机型": req["适用机型"],
                "数量": req["需求数量"],
                "part_id": req.get("part_id"),
            }
            for req in raw_requirements
        ]
    )
    notes: dict[tuple[str, str, str], list[str]] = {}
    for req in raw_requirements:
        notes.setdefault(
            spec_key(req["配件名称"], req["规格型号"], req["适用机型"]), []
        ).append(str(req.get("备注") or req.get("来源") or ""))
    for item in merged:
        item["需求数量"] = item.pop("数量")
        item["备注"] = "；".join(n for n in notes.get(line_key(item), []) if n)
    return merged


def _credential_lines_for_plan(plan_id: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records = [
        row for row in store.rows(M_RECORD)
        if str(row.get("计划ID", "")) == str(plan_id)
    ]
    returns = [
        row for row in store.rows(M_RETURN)
        if str(row.get("计划ID", "")) == str(plan_id)
    ]
    return records, returns


def _line_matches_requirement(req: dict[str, Any], line: dict[str, Any]) -> bool:
    """规格匹配：三元组一致，或双方都带 part_id 且指向同一配件档案。"""
    if line_key(line) == spec_key(
        req.get("配件名称"), req.get("规格型号"), req.get("适用机型")
    ):
        return True
    req_pid = req.get("part_id")
    line_pid = line.get("part_id")
    return bool(req_pid and line_pid and str(req_pid) == str(line_pid))


def plan_coverage(plan_id: Any) -> dict[str, Any]:
    """核验该计划的领件凭据（扣退回）是否覆盖每条所需规格与数量。"""
    requirements = plan_requirement_rows(plan_id)
    records, returns = _credential_lines_for_plan(plan_id)

    requirement_lines: list[dict[str, Any]] = []
    complete = True
    total_need = 0
    total_got = 0
    total_shortage = 0
    for req in requirements:
        need = qty(req.get("需求数量"))
        picked = 0
        returned = 0
        for record in records:
            for line in record.get("lines") or []:
                if _line_matches_requirement(req, line):
                    picked += qty(line.get("数量"))
        for ret in returns:
            for line in ret.get("lines") or []:
                if _line_matches_requirement(req, line):
                    returned += qty(line.get("数量"))
        got = max(0, picked - returned)
        shortage = max(0, need - got)
        if shortage:
            complete = False
        total_need += need
        total_got += min(got, need)
        total_shortage += shortage
        key = spec_key(req.get("配件名称"), req.get("规格型号"), req.get("适用机型"))
        requirement_lines.append(
            {
                "part_id": req.get("part_id"),
                "配件名称": key[0],
                "规格型号": key[1],
                "适用机型": key[2],
                "需求数量": need,
                "已领凭据数量": got,
                "累计领出": picked,
                "累计退回": returned,
                "缺口数量": shortage,
                "齐件": shortage == 0,
                "备注": req.get("备注", ""),
            }
        )
    return {
        "计划ID": plan_id,
        "齐件": complete,
        "是否齐件": complete,
        "需求数量合计": total_need,
        "已领覆盖合计": total_got,
        "缺口数量合计": total_shortage,
        "requirements": requirement_lines,
        "lines": requirement_lines,
        "message": "领件凭据已覆盖全部所需规格和数量"
        if complete
        else "领件凭据尚未覆盖所需规格和数量，计划维持待确认，可继续补领",
    }


def build_pick_view(
    *,
    plan_id: Any = None,
    model: str | None = None,
    keyword: str | None = None,
) -> dict[str, Any]:
    """领件视图：按适用机型分组，逐规格展示在库、预留与真正可领数量。"""
    parts = store.rows(M_PART)
    reservations = store.rows(M_RESERVATION)
    records = store.rows(M_RECORD)
    returns = store.rows(M_RETURN)

    reserved_map = reservation_totals(reservations)
    issued_map = line_totals(records)
    returned_map = line_totals(returns)

    res_docs: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in reservations:
        remaining = _reservation_remaining(row)
        if not remaining:
            continue
        key = spec_key(
            row.get("配件名称"), row.get("规格型号"), row.get("适用机型")
        )
        res_docs.setdefault(key, []).append(
            {
                "id": row.get("id"),
                "预留单号": row.get("预留单号", ""),
                "来源类型": row.get("来源类型", ""),
                "来源单号": row.get("来源单号", ""),
                "预留数量": qty(row.get("预留数量")),
                "已领数量": qty(row.get("已领数量")),
                "剩余数量": remaining,
                "状态": row.get("status", ""),
                "经办人": row.get("经办人", ""),
                "预留时间": row.get("预留时间", ""),
            }
        )

    record_docs: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for record in records:
        for line in record.get("lines") or []:
            key = line_key(line)
            record_docs.setdefault(key, []).append(
                {
                    "id": record.get("id"),
                    "凭据号": record.get("凭据号") or record.get("领取凭据号", ""),
                    "申请单号": record.get("申请单号", ""),
                    "计划ID": record.get("计划ID"),
                    "领取方式": record.get("领取方式", "正式领件"),
                    "数量": qty(line.get("数量")),
                    "领用人": record.get("领用人", ""),
                    "领取时间": record.get("领取时间", ""),
                    "状态": record.get("status", ""),
                }
            )

    return_docs: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for ret in returns:
        for line in ret.get("lines") or []:
            key = line_key(line)
            return_docs.setdefault(key, []).append(
                {
                    "id": ret.get("id"),
                    "退回单号": ret.get("退回单号", ""),
                    "凭据号": ret.get("凭据号", ""),
                    "计划ID": ret.get("计划ID"),
                    "数量": qty(line.get("数量")),
                    "退回人": ret.get("退回人", ""),
                    "退回时间": ret.get("退回时间", ""),
                }
            )

    items: list[dict[str, Any]] = []
    for part in parts:
        key = spec_key(
            part.get("配件名称"), part.get("规格型号"), part.get("适用机型")
        )
        on_hand = qty(part.get("现有数量"))
        reserved = reserved_map.get(key, 0)
        issued = issued_map.get(key, 0)
        returned = returned_map.get(key, 0)
        items.append(
            {
                "part_id": part.get("id"),
                "id": part.get("id"),
                "配件名称": key[0],
                "规格型号": key[1],
                "适用机型": key[2],
                "现有数量": on_hand,
                "在库数量": on_hand,
                "预留数量": reserved,
                "可领数量": max(0, on_hand - reserved),
                "累计领出数量": issued,
                "累计退回数量": returned,
                "已领未退数量": max(0, issued - returned),
                "最小备件量": part.get("最小备件量", ""),
                "供应商": part.get("供应商", ""),
                "备注": part.get("备注", ""),
                "reservations": res_docs.get(key, []),
                "pick_records": record_docs.get(key, []),
                "returns": return_docs.get(key, []),
            }
        )

    if model:
        needle = str(model).strip().casefold()
        items = [
            item for item in items
            if needle in item["适用机型"].casefold()
        ]
    if keyword:
        needle = str(keyword).strip().casefold()
        items = [
            item
            for item in items
            if needle in item["配件名称"].casefold()
            or needle in item["规格型号"].casefold()
            or needle in item["适用机型"].casefold()
        ]

    groups: list[dict[str, Any]] = []
    group_index: dict[str, dict[str, Any]] = {}
    for item in items:
        model_name = item["适用机型"] or "未指定机型"
        if model_name not in group_index:
            group = {"适用机型": model_name, "parts": []}
            group_index[model_name] = group
            groups.append(group)
        group_index[model_name]["parts"].append(item)

    summary = {
        "配件规格数": len(items),
        "在库数量": sum(item["在库数量"] for item in items),
        "预留数量": sum(item["预留数量"] for item in items),
        "可领数量": sum(item["可领数量"] for item in items),
    }
    result: dict[str, Any] = {
        "ok": True,
        "视图名称": "可领清单",
        "groups": groups,
        "items": items,
        "total": len(items),
        "summary": summary,
        "plan": plan_coverage(plan_id) if plan_id is not None else None,
    }
    return result


# --------------------------------------------------------------------------- #
# 写流程
# --------------------------------------------------------------------------- #

class PickWorkflow:
    """领件申请、领件、退回、预留与开工登记的事务化用例。"""

    # ---- 领件申请（同一计划同一方式幂等） ---------------------------------- #

    def find_request(
        self,
        *,
        request_id: Any = None,
        credential: str | None = None,
        plan_id: Any = None,
        mode: str = MODE_AVAILABLE,
    ) -> dict[str, Any] | None:
        requests = store.rows(M_REQUEST)
        if request_id is not None:
            row = find_row(requests, request_id)
            if row:
                return row
        if credential:
            return next(
                (
                    row
                    for row in requests
                    if row.get("凭据号") == credential
                    or row.get("申请单号") == credential
                ),
                None,
            )
        if plan_id is not None:
            return next(
                (
                    row
                    for row in requests
                    if str(row.get("计划ID", "")) == str(plan_id)
                    and row.get("领用方式") == mode
                    and row.get("status") != "已取消"
                ),
                None,
            )
        return None

    def create_request(
        self,
        *,
        plan_id: Any,
        team: str = "",
        receiver: str = "",
        mode: str = MODE_AVAILABLE,
        items: list[dict[str, Any]] | None = None,
        remark: str = "",
        idempotency_key: str | None = None,
        operator: str = "",
    ) -> tuple[dict[str, Any], bool]:
        plan = store.find(M_PLAN, plan_id)
        if plan is None:
            raise PickError(f"维保计划 {plan_id} 不存在", 404)
        if mode not in PICK_MODES:
            raise PickError(f"领用方式仅支持：{'、'.join(PICK_MODES)}", 422)

        if idempotency_key:
            existing = next(
                (
                    row
                    for row in store.rows(M_REQUEST)
                    if row.get("idempotency_key") == idempotency_key
                    and row.get("status") != "已取消"
                ),
                None,
            )
            if existing:
                return existing, True

        existing = self.find_request(plan_id=plan_id, mode=mode)
        if existing is not None:
            # 同一维保计划重发：返回原数量与原凭据，不重复建单。
            return existing, True

        # 申请明细：显式传入优先，否则取计划所需规格与数量。
        if items:
            raw_lines = merge_lines(items)
        else:
            requirements = plan_requirement_rows(plan_id)
            raw_lines = [
                {
                    "part_id": req.get("part_id"),
                    "配件名称": req["配件名称"],
                    "规格型号": req["规格型号"],
                    "适用机型": req["适用机型"],
                    "数量": req["需求数量"],
                }
                for req in requirements
            ]
        if not raw_lines:
            raise PickError(
                "领件申请缺少规格明细：请在 items 中给出配件名称、规格型号、适用机型和数量，"
                "或先为维保计划登记所需配件",
                422,
            )

        view = build_pick_view()
        available_by_key = {
            spec_key(item["配件名称"], item["规格型号"], item["适用机型"]): item["可领数量"]
            for item in view["items"]
        }
        part_by_key = {
            spec_key(item["配件名称"], item["规格型号"], item["适用机型"]): item
            for item in view["items"]
        }

        with workbench_tx() as conn:
            requests = load_rows(conn, M_REQUEST)
            # 事务内二次幂等检查，防并发重复提交。
            dup = next(
                (
                    row
                    for row in requests
                    if str(row.get("计划ID", "")) == str(plan_id)
                    and row.get("领用方式") == mode
                    and row.get("status") != "已取消"
                ),
                None,
            )
            if dup is not None:
                return dup, True

            request_id = next_id(requests)
            credential = f"LQ-{compact_ts()}-{uuid4().hex[:6]}"
            lines: list[dict[str, Any]] = []
            for raw in raw_lines:
                key = line_key(raw)
                part = part_by_key.get(key)
                part_id = raw.get("part_id") or (part.get("part_id") if part else None)
                lines.append(
                    {
                        "part_id": part_id,
                        "配件名称": key[0],
                        "规格型号": key[1],
                        "适用机型": key[2],
                        "申请数量": qty(raw["数量"]),
                        "数量": qty(raw["数量"]),
                        "已领数量": 0,
                        "可领快照": available_by_key.get(key, 0),
                    }
                )

            request_row = {
                "id": request_id,
                "status": "已提交",
                "pending": True,
                "abnormal": False,
                "申请单号": credential,
                "凭据号": credential,
                "申请凭据号": credential,
                "计划ID": plan_id,
                "电梯编号": plan.get("电梯编号", ""),
                "班组": team or plan.get("维保单位", ""),
                "领用人": receiver or plan.get("维保人员", ""),
                "领用方式": mode,
                "lines": lines,
                "申请数量合计": sum(qty(line["申请数量"]) for line in lines),
                "已领数量合计": 0,
                "凭据列表": [],
                "hold_ids": [],
                "idempotency_key": idempotency_key or f"plan:{plan_id}:{mode}",
                "提交时间": now_text(),
                "remark": remark,
            }
            requests.append(request_row)
            save_rows(conn, M_REQUEST, requests)

            audit_rows = load_rows(conn, M_AUDIT)
            audit_append(
                audit_rows,
                action="提交领件申请",
                target=credential,
                detail=(
                    f"维保计划{plan_id}按「{mode}」提交领件申请，"
                    + "；".join(
                        f"{line['配件名称']}/{line['规格型号']}×{line['申请数量']}"
                        for line in lines
                    )
                ),
                operator=operator or request_row["领用人"] or team,
            )
            save_rows(conn, M_AUDIT, audit_rows)

            if mode == MODE_RESERVE:
                # 事先预留：按申请数量生成有效预留（可领不足会在预留用例中拒绝）。
                reservations = load_rows(conn, M_RESERVATION)
                created = self._create_reservation_rows(
                    conn,
                    reservations,
                    items=lines,
                    source_type="领件申请",
                    source_no=credential,
                    plan_id=plan_id,
                    operator=operator or request_row["领用人"],
                    remark=f"领件申请{credential}事先预留",
                )
                request_row["hold_ids"] = [row["id"] for row in created]
                save_rows(conn, M_RESERVATION, reservations)
                save_rows(conn, M_REQUEST, requests)
            elif mode == MODE_COUNTER:
                # 柜台即办：提交即按申请数量正式发件。
                record, _ = self._issue_in_tx(
                    conn,
                    requests=requests,
                    request=request_row,
                    plan_id=plan_id,
                    team=request_row["班组"],
                    receiver=request_row["领用人"],
                    way="柜台即办",
                    items=[
                        {
                            "part_id": line.get("part_id"),
                            "配件名称": line["配件名称"],
                            "规格型号": line["规格型号"],
                            "适用机型": line["适用机型"],
                            "数量": line["申请数量"],
                        }
                        for line in lines
                    ],
                    remark=remark,
                    operator=operator,
                )
                audit_rows = load_rows(conn, M_AUDIT)
                audit_append(
                    audit_rows,
                    action="柜台即办领件",
                    target=record["凭据号"],
                    detail=f"申请{credential}柜台即时发件 {record['数量合计']} 件",
                    operator=operator or request_row["领用人"],
                )
                save_rows(conn, M_AUDIT, audit_rows)

            return request_row, False

    # ---- 预留 -------------------------------------------------------------- #

    def _available_map(
        self, parts: list[dict[str, Any]], reservations: list[dict[str, Any]]
    ) -> dict[tuple[str, str, str], int]:
        stock = {
            spec_key(p.get("配件名称"), p.get("规格型号"), p.get("适用机型")): qty(
                p.get("现有数量")
            )
            for p in parts
        }
        reserved = reservation_totals(reservations)
        return {key: max(0, stock.get(key, 0) - reserved.get(key, 0)) for key in stock}

    def _available_for_request(
        self,
        parts: list[dict[str, Any]],
        reservations: list[dict[str, Any]],
        request: dict[str, Any] | None,
    ) -> dict[tuple[str, str, str], int]:
        """申请视角的可领量：全局可领加上本申请自己保住的预留余量。

        申请名下的预留（hold 或事先预留）已经为该申请锁定库存，正式领件时
        会被核销，因此自动发齐时不应把这部分再次排除。
        """
        available = self._available_map(parts, reservations)
        if request is None:
            return available
        hold_ids = set(request.get("hold_ids") or [])
        source_no = request.get("凭据号") or request.get("申请单号")
        for row in reservations:
            if row.get("status") not in RES_ACTIVE:
                continue
            linked = row.get("id") in hold_ids or (
                bool(source_no) and row.get("来源单号") == source_no
            )
            if linked:
                key = line_key(row)
                available[key] = available.get(key, 0) + _reservation_remaining(row)
        return available

    def _create_reservation_rows(
        self,
        conn: sqlite3.Connection,
        reservations: list[dict[str, Any]],
        *,
        items: list[dict[str, Any]],
        source_type: str,
        source_no: str,
        plan_id: Any = "",
        operator: str = "",
        reserved_at: str = "",
        remark: str = "",
        enforce_available: bool = True,
        parts: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        lines = merge_lines(items)
        if not lines:
            raise PickError("预留明细数量无效", 422)
        if parts is None:
            parts = load_rows(conn, M_PART)
        available = self._available_map(parts, reservations)
        for line in lines:
            key = line_key(line)
            if enforce_available and line["数量"] > available.get(key, 0):
                raise PickError(
                    f"可领数量不足，无法预留「{key[0]} {key[1]}（{key[2]}）」："
                    f"当前可领 {available.get(key, 0)}，申请预留 {line['数量']}",
                    409,
                )
        doc_no = f"YL-{compact_ts()}-{uuid4().hex[:4]}"
        created: list[dict[str, Any]] = []
        for line in lines:
            row = {
                "id": next_id(reservations),
                "status": "预留中",
                "pending": True,
                "abnormal": False,
                "预留单号": doc_no,
                "来源类型": source_type,
                "来源单号": source_no,
                "计划ID": plan_id if plan_id is not None else "",
                "part_id": line.get("part_id"),
                "配件名称": line["配件名称"],
                "规格型号": line["规格型号"],
                "适用机型": line["适用机型"],
                "预留数量": line["数量"],
                "已领数量": 0,
                "预留时间": reserved_at or now_text(),
                "经办人": operator,
                "备注": remark,
            }
            reservations.append(row)
            created.append(row)
        return created

    def create_reservation(
        self,
        *,
        items: list[dict[str, Any]],
        source_type: str = "维修工单",
        source_no: str = "",
        plan_id: Any = "",
        operator: str = "",
        reserved_at: str = "",
        remark: str = "",
    ) -> dict[str, Any]:
        with workbench_tx() as conn:
            reservations = load_rows(conn, M_RESERVATION)
            parts = load_rows(conn, M_PART)
            created = self._create_reservation_rows(
                conn,
                reservations,
                items=items,
                source_type=source_type,
                source_no=source_no or source_type,
                plan_id=plan_id,
                operator=operator,
                reserved_at=reserved_at,
                remark=remark,
                parts=parts,
            )
            save_rows(conn, M_RESERVATION, reservations)
            audit_rows = load_rows(conn, M_AUDIT)
            audit_append(
                audit_rows,
                action="登记预留",
                target=created[0]["预留单号"],
                detail="；".join(
                    f"{r['配件名称']}/{r['规格型号']}×{r['预留数量']}" for r in created
                ),
                operator=operator,
            )
            save_rows(conn, M_AUDIT, audit_rows)
            return {
                "ok": True,
                "message": f"已登记预留 {len(created)} 条规格，预留单号 {created[0]['预留单号']}",
                "预留单号": created[0]["预留单号"],
                "reservations": created,
            }

    def cancel_reservation(self, reservation_id: Any) -> dict[str, Any]:
        with workbench_tx() as conn:
            reservations = load_rows(conn, M_RESERVATION)
            row = find_row(reservations, reservation_id)
            if row is None:
                raise PickError(f"预留记录 {reservation_id} 不存在", 404)
            if row.get("status") == RES_CANCELLED:
                return {
                    "ok": True,
                    "message": "该预留已撤销，可领数量已恢复",
                    "reservation": row,
                    "restored_quantity": 0,
                    "replayed": True,
                }
            if row.get("status") == RES_FULFILLED or _reservation_remaining(row) <= 0:
                raise PickError(
                    "预留已全部领取，不能撤销；已领走的部件须登记退回记录后才能再次计入可领",
                    409,
                )
            restored = _reservation_remaining(row)
            row["status"] = RES_CANCELLED
            row["pending"] = False
            row["abnormal"] = True
            row["撤销时间"] = now_text()
            save_rows(conn, M_RESERVATION, reservations)

            audit_rows = load_rows(conn, M_AUDIT)
            audit_append(
                audit_rows,
                action="撤销预留",
                target=row.get("预留单号", str(row.get("id"))),
                detail=(
                    f"撤销未领取预留 {row.get('配件名称')}/{row.get('规格型号')} "
                    f"恢复可领 {restored} 件（来源 {row.get('来源单号', '')}）"
                ),
                operator=row.get("经办人", ""),
            )
            save_rows(conn, M_AUDIT, audit_rows)

            view = build_pick_view()
            return {
                "ok": True,
                "message": f"预留已撤销，恢复可领数量 {restored} 件",
                "reservation": row,
                "restored_quantity": restored,
                "view": view,
            }

    def hold_request(self, request_id: Any, *, operator: str = "") -> dict[str, Any]:
        """仓库按申请保住当时可领的一只/若干件（申请同意的「先保住、后补领」安排）。"""
        with workbench_tx() as conn:
            requests = load_rows(conn, M_REQUEST)
            request = find_row(requests, request_id)
            if request is None:
                raise PickError(f"领件申请 {request_id} 不存在", 404)
            if request.get("status") == "已取消":
                raise PickError("领件申请已取消，不能保住库存", 409)
            parts = load_rows(conn, M_PART)
            reservations = load_rows(conn, M_RESERVATION)
            available = self._available_map(parts, reservations)
            hold_items = []
            for line in request.get("lines") or []:
                remaining_request = qty(line.get("申请数量")) - qty(line.get("已领数量"))
                if remaining_request <= 0:
                    continue
                key = line_key(line)
                protect = min(remaining_request, available.get(key, 0))
                if protect > 0:
                    hold_items.append(
                        {
                            "part_id": line.get("part_id"),
                            "配件名称": key[0],
                            "规格型号": key[1],
                            "适用机型": key[2],
                            "数量": protect,
                        }
                    )
            if not hold_items:
                raise PickError("当前没有可保住的可领数量", 409)
            created = self._create_reservation_rows(
                conn,
                reservations,
                items=hold_items,
                source_type="领件申请",
                source_no=request.get("凭据号", ""),
                plan_id=request.get("计划ID"),
                operator=operator or request.get("领用人", ""),
                remark=f"为领件申请{request.get('凭据号')}保住当时可领量",
                parts=parts,
            )
            request.setdefault("hold_ids", []).extend(row["id"] for row in created)
            save_rows(conn, M_RESERVATION, reservations)
            save_rows(conn, M_REQUEST, requests)
            return {
                "ok": True,
                "message": f"已为申请 {request.get('凭据号')} 保住 {len(created)} 条规格的可领量",
                "request": request,
                "reservations": created,
            }

    # ---- 正式领件 ---------------------------------------------------------- #

    def _resolve_part(
        self, parts: list[dict[str, Any]], line: dict[str, Any]
    ) -> dict[str, Any] | None:
        if line.get("part_id"):
            part = find_row(parts, line["part_id"])
            if part:
                return part
        key = line_key(line)
        return next(
            (
                p
                for p in parts
                if spec_key(
                    p.get("配件名称"), p.get("规格型号"), p.get("适用机型")
                )
                == key
            ),
            None,
        )

    def _consume_holds(
        self,
        reservations: list[dict[str, Any]],
        request: dict[str, Any],
        issue_lines: list[dict[str, Any]],
    ) -> None:
        hold_ids = set(request.get("hold_ids") or [])
        source_no = request.get("凭据号") or request.get("申请单号")
        for line in issue_lines:
            key = line_key(line)
            need = qty(line["数量"])
            for row in reservations:
                if row.get("status") not in RES_ACTIVE:
                    continue
                linked = (
                    row.get("id") in hold_ids
                    or (source_no and row.get("来源单号") == source_no)
                )
                if not linked:
                    continue
                if spec_key(
                    row.get("配件名称"), row.get("规格型号"), row.get("适用机型")
                ) != key:
                    continue
                remaining = _reservation_remaining(row)
                used = min(remaining, need)
                if used <= 0:
                    continue
                row["已领数量"] = qty(row.get("已领数量")) + used
                need -= used
                if qty(row["已领数量"]) >= qty(row.get("预留数量")):
                    row["status"] = RES_FULFILLED
                    row["pending"] = False
                else:
                    row["status"] = "部分领取"
                    row["pending"] = True
                if need <= 0:
                    break

    def _issue_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        requests: list[dict[str, Any]],
        request: dict[str, Any] | None,
        plan_id: Any,
        team: str,
        receiver: str,
        way: str,
        items: list[dict[str, Any]] | None,
        remark: str,
        operator: str,
        consume_holds: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        records = load_rows(conn, M_RECORD)
        parts = load_rows(conn, M_PART)
        reservations = load_rows(conn, M_RESERVATION)

        if items:
            issue_lines = merge_lines(items)
        elif request is not None:
            # 未指定明细：首次正式领件按当时实际可用量发齐（不超过申请待领量；
            # 申请自己保住的预留视为本申请可用）。
            available = self._available_for_request(parts, reservations, request)
            issue_lines = []
            for line in request.get("lines") or []:
                remaining_request = qty(line.get("申请数量")) - qty(line.get("已领数量"))
                if remaining_request <= 0:
                    continue
                key = line_key(line)
                take = min(remaining_request, available.get(key, 0))
                if take > 0:
                    issue_lines.append(
                        {
                            "part_id": line.get("part_id"),
                            "配件名称": key[0],
                            "规格型号": key[1],
                            "适用机型": key[2],
                            "数量": take,
                        }
                    )
        else:
            raise PickError("正式领件必须提供 items 明细，或关联领件申请", 422)

        if not issue_lines:
            raise PickError("当前没有可领数量（可领量为 0，或申请数量已全部领取）", 409)

        # 在库校验与扣减（领件是实际出库，直接减少现有量）。
        for line in issue_lines:
            part = self._resolve_part(parts, line)
            if part is None:
                raise PickError(
                    f"配件档案不存在：{line['配件名称']} / {line['规格型号']} / {line['适用机型']}",
                    404,
                )
            on_hand = qty(part.get("现有数量"))
            if line["数量"] > on_hand:
                raise PickError(
                    f"在库数量不足：{line['配件名称']} {line['规格型号']}（{line['适用机型']}）"
                    f"当前在库 {on_hand}，本次要领 {line['数量']}",
                    409,
                )
        for line in issue_lines:
            part = self._resolve_part(parts, line)
            part["现有数量"] = qty(part.get("现有数量")) - line["数量"]
        save_rows(conn, M_PART, parts)

        record_id = next_id(records)
        credential = f"LL-{compact_ts()}-{uuid4().hex[:6]}"
        record = {
            "id": record_id,
            "status": "已领出",
            "pending": False,
            "abnormal": False,
            "凭据号": credential,
            "领取凭据号": credential,
            "领件单号": credential,
            "申请单号": request.get("凭据号") if request else "",
            "申请凭据号": request.get("凭据号") if request else "",
            "申请ID": request.get("id") if request else None,
            "计划ID": plan_id,
            "班组": team or (request.get("班组") if request else ""),
            "领用人": receiver or (request.get("领用人") if request else ""),
            "领取方式": way,
            "领取时间": now_text(),
            "lines": issue_lines,
            "数量合计": sum(line["数量"] for line in issue_lines),
            "退回数量合计": 0,
            "remark": remark,
        }
        records.append(record)
        save_rows(conn, M_RECORD, records)

        if request is not None:
            for line in request.get("lines") or []:
                key = line_key(line)
                issued_here = sum(
                    l["数量"] for l in issue_lines if line_key(l) == key
                )
                line["已领数量"] = qty(line.get("已领数量")) + issued_here
            request["已领数量合计"] = sum(
                qty(line.get("已领数量")) for line in request.get("lines") or []
            )
            all_done = bool(request.get("lines")) and all(
                qty(line.get("已领数量")) >= qty(line.get("申请数量"))
                for line in request["lines"]
            )
            request["status"] = "已齐件" if all_done else "部分领取"
            request["pending"] = not all_done
            request.setdefault("凭据列表", []).append(credential)
            if consume_holds:
                self._consume_holds(reservations, request, issue_lines)
                save_rows(conn, M_RESERVATION, reservations)
            save_rows(conn, M_REQUEST, requests)

        return record, request

    def issue(
        self,
        *,
        request_id: Any = None,
        credential: str | None = None,
        plan_id: Any = None,
        team: str = "",
        receiver: str = "",
        way: str = "正式领件",
        items: list[dict[str, Any]] | None = None,
        remark: str = "",
        operator: str = "",
        consume_holds: bool = True,
    ) -> dict[str, Any]:
        request = self.find_request(request_id=request_id, credential=credential)
        if request is not None:
            request_id = request["id"]
            plan_id = plan_id or request.get("计划ID")
            team = team or request.get("班组", "")
            receiver = receiver or request.get("领用人", "")
        if plan_id is not None:
            plan = store.find(M_PLAN, plan_id)
            if plan is None:
                raise PickError(f"维保计划 {plan_id} 不存在", 404)
        if way not in ("正式领件", "补领", "柜台即办"):
            way = "正式领件"

        with workbench_tx() as conn:
            requests = load_rows(conn, M_REQUEST)
            # 重新取事务内的申请对象，保证回写最新。
            tx_request = find_row(requests, request["id"]) if request else None
            record, updated_request = self._issue_in_tx(
                conn,
                requests=requests,
                request=tx_request,
                plan_id=plan_id,
                team=team,
                receiver=receiver or operator,
                way=way,
                items=items,
                remark=remark,
                operator=operator,
                consume_holds=consume_holds,
            )
            audit_rows = load_rows(conn, M_AUDIT)
            audit_append(
                audit_rows,
                action=way,
                target=record["凭据号"],
                detail=(
                    f"计划{plan_id or '-'} {way} {record['数量合计']} 件："
                    + "；".join(
                        f"{l['配件名称']}/{l['规格型号']}×{l['数量']}"
                        for l in record["lines"]
                    )
                ),
                operator=operator or receiver or team,
            )
            save_rows(conn, M_AUDIT, audit_rows)

        return {
            "ok": True,
            "message": f"{way}完成，领件凭据 {record['凭据号']}，共 {record['数量合计']} 件",
            "record": record,
            "credential": record["凭据号"],
            "凭据号": record["凭据号"],
            "request": updated_request,
            "coverage": plan_coverage(plan_id) if plan_id is not None else None,
        }

    # ---- 退回 -------------------------------------------------------------- #

    def return_parts(
        self,
        record_id: Any,
        *,
        items: list[dict[str, Any]] | None = None,
        returned_by: str = "",
        reason: str = "",
        remark: str = "",
        operator: str = "",
    ) -> dict[str, Any]:
        with workbench_tx() as conn:
            records = load_rows(conn, M_RECORD)
            returns = load_rows(conn, M_RETURN)
            parts = load_rows(conn, M_PART)

            record = find_row(records, record_id)
            if record is None:
                record = next(
                    (r for r in records if r.get("凭据号") == str(record_id)), None
                )
            if record is None:
                raise PickError(f"领件凭据 {record_id} 不存在", 404)

            prior_returns = line_totals(
                returns, credential=record.get("凭据号")
            )
            issued_by_key = {line_key(line): qty(line.get("数量")) for line in record.get("lines") or []}

            if items:
                wanted = merge_lines(items)
                return_lines: list[dict[str, Any]] = []
                for line in wanted:
                    key = line_key(line)
                    issued = issued_by_key.get(key, 0)
                    already = prior_returns.get(key, 0)
                    allowed = max(0, issued - already)
                    if line["数量"] > allowed:
                        raise PickError(
                            f"退回数量超过可退数量：{key[0]} {key[1]} "
                            f"凭据领用 {issued}，已退 {already}，本次退 {line['数量']}",
                            409,
                        )
                    return_lines.append(line)
            else:
                return_lines = []
                for line in record.get("lines") or []:
                    key = line_key(line)
                    allowed = max(0, qty(line.get("数量")) - prior_returns.get(key, 0))
                    if allowed > 0:
                        return_lines.append(
                            {
                                "part_id": line.get("part_id"),
                                "配件名称": key[0],
                                "规格型号": key[1],
                                "适用机型": key[2],
                                "数量": allowed,
                            }
                        )
            if not return_lines:
                raise PickError("该凭据没有可退回的部件（可能已全部退回）", 409)

            # 退回入库：已领走部件凭退回记录重新计入可领。
            for line in return_lines:
                part = self._resolve_part(parts, line)
                if part is None:
                    raise PickError(
                        f"配件档案不存在：{line['配件名称']} / {line['规格型号']}", 404
                    )
                part["现有数量"] = qty(part.get("现有数量")) + line["数量"]
            save_rows(conn, M_PART, parts)

            return_id = next_id(returns)
            return_no = f"TH-{compact_ts()}-{uuid4().hex[:6]}"
            return_row = {
                "id": return_id,
                "status": "已退回",
                "pending": False,
                "abnormal": False,
                "退回单号": return_no,
                "凭据号": record.get("凭据号", ""),
                "记录ID": record.get("id"),
                "计划ID": record.get("计划ID"),
                "退回人": returned_by or operator,
                "退回时间": now_text(),
                "原因": reason,
                "lines": return_lines,
                "数量合计": sum(line["数量"] for line in return_lines),
                "remark": remark,
            }
            returns.append(return_row)
            save_rows(conn, M_RETURN, returns)

            # 回写凭据累计退回与状态。
            after_returns = line_totals(returns, credential=record.get("凭据号"))
            all_returned = True
            for line in record.get("lines") or []:
                key = line_key(line)
                returned_total = after_returns.get(key, 0)
                line["退回数量"] = returned_total
                if returned_total < qty(line.get("数量")):
                    all_returned = False
            record["退回数量合计"] = sum(
                qty(line.get("退回数量")) for line in record.get("lines") or []
            )
            record["status"] = "已退回" if all_returned else "已领出"
            save_rows(conn, M_RECORD, records)

            audit_rows = load_rows(conn, M_AUDIT)
            audit_append(
                audit_rows,
                action="配件退回",
                target=return_no,
                detail=(
                    f"凭据{record.get('凭据号')}退回 {return_row['数量合计']} 件："
                    + "；".join(
                        f"{l['配件名称']}/{l['规格型号']}×{l['数量']}"
                        for l in return_lines
                    )
                ),
                operator=returned_by or operator,
            )
            save_rows(conn, M_AUDIT, audit_rows)

            plan_id = record.get("计划ID")
            return {
                "ok": True,
                "message": f"退回登记完成，退回单号 {return_no}，{return_row['数量合计']} 件已重新计入可领",
                "return": return_row,
                "退回单号": return_no,
                "record": record,
                "coverage": plan_coverage(plan_id) if plan_id is not None else None,
                "view": build_pick_view(),
            }

    # ---- 开工登记 ---------------------------------------------------------- #

    def register_work_start(
        self,
        plan_id: Any,
        *,
        team: str = "",
        leader: str = "",
        started_at: str = "",
        remark: str = "",
        operator: str = "",
    ) -> dict[str, Any]:
        with workbench_tx() as conn:
            plans = load_rows(conn, M_PLAN)
            plan = find_row(plans, plan_id)
            if plan is None:
                raise PickError(f"维保计划 {plan_id} 不存在", 404)
            workstarts = load_rows(conn, M_WORKSTART)
            records = [
                r for r in load_rows(conn, M_RECORD)
                if str(r.get("计划ID", "")) == str(plan_id)
            ]
            credentials = [r.get("凭据号", "") for r in records if r.get("凭据号")]

            ws_id = next_id(workstarts)
            start_no = f"KG-{compact_ts()}-{uuid4().hex[:6]}"
            row = {
                "id": ws_id,
                "status": "已登记",
                "pending": False,
                "abnormal": False,
                "开工单号": start_no,
                "计划ID": plan_id,
                "电梯编号": plan.get("电梯编号", ""),
                "班组": team or plan.get("维保单位", ""),
                "负责人": leader or plan.get("维保人员", ""),
                "开工时间": started_at or now_text(),
                "领件凭据": "、".join(credentials),
                "凭据列表": credentials,
                "remark": remark,
            }
            workstarts.append(row)
            save_rows(conn, M_WORKSTART, workstarts)

            plan["状态"] = "执行中"
            save_rows(conn, M_PLAN, plans)

            audit_rows = load_rows(conn, M_AUDIT)
            audit_append(
                audit_rows,
                action="登记开工",
                target=start_no,
                detail=f"维保计划{plan_id}（{plan.get('电梯编号', '')}）班组开工，关联领件凭据：{'、'.join(credentials) or '无'}",
                operator=operator or leader or plan.get("维保人员", ""),
            )
            save_rows(conn, M_AUDIT, audit_rows)

            return {
                "ok": True,
                "message": f"开工已登记（{start_no}），计划业务状态更新为执行中",
                "workstart": row,
                "开工单号": start_no,
                "plan": plan,
                "coverage": plan_coverage(plan_id),
            }

    # ---- 计划齐件确认（供 PlanService 动作复用） ------------------------- #

    def confirm_plan(self, plan_id: Any, *, operator: str = "") -> dict[str, Any]:
        from app.services import service_for

        plan_service = service_for("plan")
        entry, message = plan_service.run_action(plan_id, "提交维保计划")
        coverage = plan_coverage(plan_id)
        if entry is None:
            # 核验未通过：动作不修改计划状态，回传当前真实状态（通常仍为待确认）。
            current = store.find(M_PLAN, plan_id) or {}
            return {
                "ok": False,
                "status": current.get("status", "待确认"),
                "message": message,
                "coverage": coverage,
            }
        with workbench_tx() as conn:
            audit_rows = load_rows(conn, M_AUDIT)
            audit_append(
                audit_rows,
                action="提交维保计划",
                target=f"PLAN-{plan_id}",
                detail=f"领件凭据齐件核验通过，维保计划 {plan_id} 记为已确认",
                operator=operator,
            )
            save_rows(conn, M_AUDIT, audit_rows)
        return {
            "ok": True,
            "status": entry.get("status", "已确认"),
            "message": message,
            "plan": entry,
            "coverage": coverage,
        }


pick_workflow = PickWorkflow()
