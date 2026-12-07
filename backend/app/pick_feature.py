"""领件视图与领件流程 API。

- GET  /api/pick[/view|/list]                 按适用机型排列的可领清单（在库/预留/可领）
- GET  /api/pick/plans/{plan_id}             某维保计划的清单与齐件覆盖
- GET  /api/pick/plans/{plan_id}/coverage     领件凭据覆盖核验
- POST /api/pick/requests                    提交领件申请（同一计划重发返回原单原凭据）
- POST /api/pick/requests/{id}/hold          仓库先保住当时可领量
- POST /api/pick/issue（/records、/requests/{id}/issue）  正式领件/补领，出具领件凭据
- POST /api/pick/records/{id}/return          已领部件退回登记（恢复可领）
- POST /api/pick/returns                      按凭据号退回的别名入口
- POST /api/pick/reservations                 登记预留（如老工单预订）
- POST /api/pick/reservations/{id}/cancel    撤销未领取预留（恢复数量）
- POST /api/pick/plans/{plan_id}/start       登记开工
- POST /api/pick/plans/{plan_id}/confirm       齐件核验后提交维保计划

通用资源路由 /api/{module} 同时提供 reservation、pickrequest、pickrecord、
partreturn、planpart、workstart 的列表、详情与动作入口。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.services.picking import (
    MODE_AVAILABLE,
    MODE_COUNTER,
    MODE_RESERVE,
    PICK_MODES,
    PickError,
    build_pick_view,
    plan_coverage,
    pick_workflow,
)

router = APIRouter(prefix="/api/pick", tags=["领件清单与领件流程"])

# 领用方式中英文别名，统一归一到领域内的中文标准值。
MODE_ALIASES = {
    "按可供情况": MODE_AVAILABLE, "按可供": MODE_AVAILABLE, "可供情况": MODE_AVAILABLE,
    "available": MODE_AVAILABLE, "availability": MODE_AVAILABLE,
    "by_available": MODE_AVAILABLE, "pick_by_availability": MODE_AVAILABLE,
    "事先预留": MODE_RESERVE, "预留": MODE_RESERVE, "事前预留": MODE_RESERVE,
    "reserve": MODE_RESERVE, "reservation": MODE_RESERVE,
    "pre_reserve": MODE_RESERVE, "pre-reserve": MODE_RESERVE, "prereserved": MODE_RESERVE,
    "柜台即办": MODE_COUNTER, "柜台": MODE_COUNTER, "即时办理": MODE_COUNTER,
    "counter": MODE_COUNTER, "over_the_counter": MODE_COUNTER,
    "otc": MODE_COUNTER, "immediate": MODE_COUNTER,
}

WAY_ALIASES = {
    "正式领件": "正式领件", "正式": "正式领件", "首次领件": "正式领件",
    "issue": "正式领件", "pick": "正式领件", "claim": "正式领件", "first": "正式领件",
    "补领": "补领", "补充领取": "补领", "补料": "补领",
    "supplement": "补领", "replenish": "补领", "backfill": "补领", "additional": "补领",
    "柜台即办": "柜台即办", "柜台": "柜台即办", "counter": "柜台即办", "immediate": "柜台即办",
}


def _normalize_mode(value: Any) -> str:
    if value is None:
        return MODE_AVAILABLE
    text = str(value).strip()
    return MODE_ALIASES.get(text) or MODE_ALIASES.get(text.casefold(), text)


def _normalize_way(value: Any) -> str:
    if value is None:
        return "正式领件"
    text = str(value).strip()
    return WAY_ALIASES.get(text) or WAY_ALIASES.get(text.casefold(), text or "正式领件")


# --------------------------------------------------------------------------- #
# 宽松入参解析：同时接受中文字段名与英文别名，便于班组端/脚本对接
# --------------------------------------------------------------------------- #

def _first(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def _as_lines(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, dict):
        value = [value]
    lines: list[dict[str, Any]] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        lines.append(
            {
                "part_id": _first(raw, "part_id", "partId", "配件ID", "配件记录ID"),
                "配件名称": _first(raw, "配件名称", "name", "part_name"),
                "规格型号": _first(raw, "规格型号", "spec", "spec_model", "规格"),
                "适用机型": _first(raw, "适用机型", "model", "machine_model", "机型"),
                "数量": _first(
                    raw, "数量", "qty", "quantity", "需求数量", "预留数量", default=1
                ),
            }
        )
    return lines


def _raise_pick_error(error: PickError) -> None:
    raise HTTPException(status_code=error.status_code, detail=error.message)


# --------------------------------------------------------------------------- #
# 领件视图
# --------------------------------------------------------------------------- #

@router.get("", summary="领件视图：按适用机型排列的可领清单")
@router.get("/view", summary="领件视图：在库、预留与真正可领规格数量")
@router.get("/list", summary="可领清单（同 /api/pick/view）")
def pick_view(
    plan_id: int | None = Query(default=None, description="关联维保计划，附带需求覆盖"),
    model: str | None = Query(default=None, description="按适用机型过滤"),
    keyword: str | None = Query(default=None, description="按名称/规格/机型关键字过滤"),
) -> dict[str, Any]:
    return build_pick_view(plan_id=plan_id, model=model, keyword=keyword)


@router.get("/plans/{plan_id}", summary="维保计划的可领清单与齐件情况")
@router.get("/plans/{plan_id}/checklist", summary="维保计划领件清单")
def plan_checklist(plan_id: int) -> dict[str, Any]:
    view = build_pick_view(plan_id=plan_id)
    return {
        "ok": True,
        "plan_id": plan_id,
        "coverage": view["plan"],
        "齐件": view["plan"]["齐件"],
        "groups": view["groups"],
        "items": view["items"],
        "summary": view["summary"],
        "message": view["plan"]["message"],
    }


@router.get("/plans/{plan_id}/coverage", summary="核验领件凭据是否覆盖计划所需规格数量")
def plan_coverage_endpoint(plan_id: int) -> dict[str, Any]:
    coverage = plan_coverage(plan_id)
    return {"ok": True, **coverage}


# --------------------------------------------------------------------------- #
# 领件申请（一次提交，重发幂等）
# --------------------------------------------------------------------------- #

@router.post("/requests", summary="提交按可供情况领件的申请（同计划重发返回原单原凭据）")
@router.post("/request", summary="提交领件申请（别名）")
def create_pick_request(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    plan_id = _first(payload, "plan_id", "planId", "plan", "计划ID", "计划编号")
    if plan_id is None:
        raise HTTPException(status_code=422, detail="缺少 plan_id（计划ID）")
    mode = _normalize_mode(
        _first(payload, "mode", "领用方式", "领取方式", "type", "request_mode",
               default=MODE_AVAILABLE)
    )
    if mode not in PICK_MODES:
        raise HTTPException(
            status_code=422, detail=f"领用方式仅支持：{'、'.join(PICK_MODES)}"
        )
    try:
        request, replayed = pick_workflow.create_request(
            plan_id=plan_id,
            team=str(_first(payload, "team", "班组", "申领班组", default="") or ""),
            receiver=str(_first(payload, "receiver", "领用人", "负责人", default="") or ""),
            mode=mode,
            items=_as_lines(_first(payload, "items", "明细", "lines", "parts", "零件清单")),
            remark=str(_first(payload, "remark", "备注", default="") or ""),
            idempotency_key=_first(payload, "idempotency_key", "幂等键", "request_key"),
            operator=str(_first(payload, "operator", "经办人", "操作人", default="") or ""),
        )
    except PickError as error:
        _raise_pick_error(error)
    return {
        "ok": True,
        "replayed": replayed,
        "idempotent": replayed,
        "message": (
            "同一维保计划的领件请求已提交，返回原申请数量与凭据"
            if replayed
            else f"领件申请已受理，凭据号 {request['凭据号']}；按可供情况领件，不事先预留、不柜台即办"
            if mode == "按可供情况"
            else f"领件申请已受理（{mode}），凭据号 {request['凭据号']}"
        ),
        "request": request,
        "凭据号": request["凭据号"],
        "申请单号": request["申请单号"],
        "lines": request["lines"],
        "credentials": request.get("凭据列表", []),
    }


@router.post("/requests/{request_id}/hold", summary="仓库为申请保住当时的可领量（先保一只、后续补领）")
def hold_request(request_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return pick_workflow.hold_request(
            request_id,
            operator=str(_first(payload, "operator", "经办人", "操作人", default="") or ""),
        )
    except PickError as error:
        _raise_pick_error(error)


# --------------------------------------------------------------------------- #
# 正式领件 / 补领（出具领件凭据，扣减在库）
# --------------------------------------------------------------------------- #

def _issue_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return dict(
        request_id=_first(
            payload, "request_id", "requestId", "pick_request_id",
            "申请ID", "申请记录ID", "领件申请ID",
        ),
        credential=_first(payload, "credential", "凭据号", "申请单号", "申请凭据号"),
        plan_id=_first(payload, "plan_id", "planId", "plan", "计划ID"),
        team=str(_first(payload, "team", "班组", "领用班组", default="") or ""),
        receiver=str(_first(payload, "receiver", "领用人", "领取人", "负责人", default="") or ""),
        way=_normalize_way(
            _first(payload, "way", "领取方式", "领件方式", "mode", "type",
                  default="正式领件")
        ),
        items=_as_lines(_first(payload, "items", "明细", "lines", "parts", "零件清单")),
        remark=str(_first(payload, "remark", "备注", default="") or ""),
        operator=str(_first(payload, "operator", "经办人", "操作人", default="") or ""),
        consume_holds=bool(_first(payload, "consume_holds", "核销预留", default=True)),
    )


@router.post("/issue", summary="正式领件/补领：按清单出具领件凭据并扣减在库")
def issue_pick(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return pick_workflow.issue(**_issue_payload(payload))
    except PickError as error:
        _raise_pick_error(error)


@router.post("/records", summary="登记维保实际领件（同 /api/pick/issue）")
def create_pick_record(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return issue_pick(payload)


@router.post("/requests/{request_id}/issue", summary="针对指定领件申请正式领件")
def issue_for_request(
    request_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    payload = dict(payload)
    payload.setdefault("request_id", request_id)
    try:
        return pick_workflow.issue(**_issue_payload(payload))
    except PickError as error:
        _raise_pick_error(error)


router.add_api_route(
    "/request/{request_id}/issue", issue_for_request, methods=["POST"],
    summary="针对指定领件申请正式领件（单数路径别名）",
    operation_id="issue_for_request_singular_alias",
)


@router.get("/records", summary="列出实际领件凭据，可按计划过滤")
def list_pick_records(plan_id: int | None = Query(default=None)) -> list[dict[str, Any]]:
    from app.store import store

    rows = store.rows("pickrecord")
    if plan_id is not None:
        rows = [row for row in rows if str(row.get("计划ID", "")) == str(plan_id)]
    return list(reversed(rows))


# --------------------------------------------------------------------------- #
# 退回
# --------------------------------------------------------------------------- #

@router.post("/records/{record_id}/return", summary="已领部件退回登记，恢复可领数量")
def return_parts(
    record_id: str, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    try:
        return pick_workflow.return_parts(
            record_id,
            items=_as_lines(_first(payload, "items", "明细", "lines", "parts")),
            returned_by=str(_first(payload, "returned_by", "退回人", "经办人", default="") or ""),
            reason=str(_first(payload, "reason", "原因", "退回原因", default="") or ""),
            remark=str(_first(payload, "remark", "备注", default="") or ""),
            operator=str(_first(payload, "operator", "操作人", default="") or ""),
        )
    except PickError as error:
        _raise_pick_error(error)


@router.post("/returns", summary="按领件凭据号登记退回（别名入口）")
def return_by_credential(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    record_ref = _first(payload, "record_id", "recordId", "记录ID", "凭据号", "credential")
    if record_ref is None:
        raise HTTPException(status_code=422, detail="缺少 record_id 或凭据号")
    try:
        return pick_workflow.return_parts(
            record_ref,
            items=_as_lines(_first(payload, "items", "明细", "lines", "parts")),
            returned_by=str(_first(payload, "returned_by", "退回人", default="") or ""),
            reason=str(_first(payload, "reason", "原因", default="") or ""),
            remark=str(_first(payload, "remark", "备注", default="") or ""),
            operator=str(_first(payload, "operator", "操作人", default="") or ""),
        )
    except PickError as error:
        _raise_pick_error(error)


# --------------------------------------------------------------------------- #
# 预留与撤销
# --------------------------------------------------------------------------- #

@router.post("/reservations", summary="登记配件预留（如老工单预订）")
def create_reservation(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    try:
        return pick_workflow.create_reservation(
            items=_as_lines(_first(payload, "items", "明细", "lines", "parts")),
            source_type=str(_first(payload, "source_type", "来源类型", default="维修工单") or "维修工单"),
            source_no=str(_first(payload, "source_no", "来源单号", "工单编号", default="") or ""),
            plan_id=_first(payload, "plan_id", "计划ID", default=""),
            operator=str(_first(payload, "operator", "经办人", default="") or ""),
            reserved_at=str(_first(payload, "reserved_at", "预留时间", default="") or ""),
            remark=str(_first(payload, "remark", "备注", default="") or ""),
        )
    except PickError as error:
        _raise_pick_error(error)


@router.post("/reservations/{reservation_id}/cancel", summary="撤销未领取预留，恢复可领数量")
def cancel_reservation(reservation_id: int) -> dict[str, Any]:
    try:
        return pick_workflow.cancel_reservation(reservation_id)
    except PickError as error:
        _raise_pick_error(error)


# --------------------------------------------------------------------------- #
# 开工登记与计划齐件确认
# --------------------------------------------------------------------------- #

@router.post("/plans/{plan_id}/start", summary="班组正式领件后登记开工")
def register_work_start(
    plan_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    try:
        return pick_workflow.register_work_start(
            plan_id,
            team=str(_first(payload, "team", "班组", default="") or ""),
            leader=str(_first(payload, "leader", "负责人", "班组长", default="") or ""),
            started_at=str(_first(payload, "started_at", "开工时间", default="") or ""),
            remark=str(_first(payload, "remark", "备注", default="") or ""),
            operator=str(_first(payload, "operator", "操作人", default="") or ""),
        )
    except PickError as error:
        _raise_pick_error(error)


@router.post("/plans/{plan_id}/confirm", summary="核验领件凭据覆盖后提交维保计划（齐件才已确认）")
def confirm_plan(
    plan_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    return pick_workflow.confirm_plan(
        plan_id,
        operator=str(_first(payload, "operator", "操作人", default="") or ""),
    )


# --------------------------------------------------------------------------- #
# 跨路径别名入口：兼容 /api/pick-view、/api/pick-requests、/api/reservations
# 等常见命名；全部复用同一组用例函数，不产生第二套业务逻辑。
# --------------------------------------------------------------------------- #

alias_router = APIRouter(tags=["领件流程别名入口"])

alias_router.add_api_route(
    "/api/pick-view", pick_view, methods=["GET"],
    summary="领件视图（别名）", operation_id="pick_view_hyphen_alias",
)
alias_router.add_api_route(
    "/api/pick-list", pick_view, methods=["GET"],
    summary="可领清单（别名）", operation_id="pick_list_hyphen_alias",
)
alias_router.add_api_route(
    "/api/part/pick-view", pick_view, methods=["GET"],
    summary="配件模块下的领件视图（别名）", operation_id="part_pick_view_alias",
)
alias_router.add_api_route(
    "/api/part/pick-list", pick_view, methods=["GET"],
    summary="配件模块下的可领清单（别名）", operation_id="part_pick_list_alias",
)
alias_router.add_api_route(
    "/api/pick-requests", create_pick_request, methods=["POST"],
    summary="提交领件申请（复数路径别名）", operation_id="create_pick_request_plural_alias",
)
alias_router.add_api_route(
    "/api/pick-requests/{request_id}/issue", issue_for_request, methods=["POST"],
    summary="针对申请正式领件（别名）",
    operation_id="issue_for_request_plural_alias",
)
alias_router.add_api_route(
    "/api/reservations", create_reservation, methods=["POST"],
    summary="登记预留（复数路径别名）", operation_id="create_reservation_plural_alias",
)
alias_router.add_api_route(
    "/api/reservations/{reservation_id}/cancel", cancel_reservation, methods=["POST"],
    summary="撤销预留（复数路径别名）", operation_id="cancel_reservation_plural_alias",
)
alias_router.add_api_route(
    "/api/part-returns", return_by_credential, methods=["POST"],
    summary="退回登记（别名）", operation_id="return_by_credential_hyphen_alias",
)
alias_router.add_api_route(
    "/api/plans/{plan_id}/start", register_work_start, methods=["POST"],
    summary="登记开工（计划路径别名）", operation_id="register_work_start_plan_alias",
)
alias_router.add_api_route(
    "/api/plans/{plan_id}/confirm", confirm_plan, methods=["POST"],
    summary="齐件核验后确认计划（计划路径别名）", operation_id="confirm_plan_path_alias",
)

# --------------------------------------------------------------------------- #
# 更多动词/列表别名，全部复用既有用例与查询。
# --------------------------------------------------------------------------- #

def list_pick_requests(
    plan_id: int | None = Query(default=None),
) -> list[dict[str, Any]]:
    from app.store import store

    rows = store.rows("pickrequest")
    if plan_id is not None:
        rows = [row for row in rows if str(row.get("计划ID", "")) == str(plan_id)]
    return list(reversed(rows))


def list_reservations(
    status: str | None = Query(default=None),
    plan_id: int | None = Query(default=None),
) -> list[dict[str, Any]]:
    from app.store import store

    rows = store.rows("reservation")
    if status:
        rows = [row for row in rows if row.get("status") == status]
    if plan_id is not None:
        rows = [row for row in rows if str(row.get("计划ID", "")) == str(plan_id)]
    return list(reversed(rows))


def cancel_reservation_by_body(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    reservation_id = _first(
        payload, "reservation_id", "reservationId", "id", "预留记录ID", "预留id"
    )
    if reservation_id is None:
        raise HTTPException(status_code=422, detail="缺少 reservation_id")
    try:
        return pick_workflow.cancel_reservation(reservation_id)
    except PickError as error:
        _raise_pick_error(error)


router.add_api_route("/requests", list_pick_requests, methods=["GET"],
                     summary="列出领件申请（可按计划过滤）",
                     operation_id="list_pick_requests_under_pick")
router.add_api_route("/reservations", list_reservations, methods=["GET"],
                     summary="列出预留记录（可按状态/计划过滤）",
                     operation_id="list_reservations_under_pick")
for verb_path, op_id in (
    ("/claim", "pick_claim_alias"),
    ("/receive", "pick_receive_alias"),
    ("/fulfill", "pick_fulfill_alias"),
    ("/pick", "pick_pick_alias"),
):
    router.add_api_route(verb_path, issue_pick, methods=["POST"],
                         summary="正式领件（动词别名，同 /api/pick/issue）",
                         operation_id=op_id)
router.add_api_route("/apply", create_pick_request, methods=["POST"],
                     summary="提交领件申请（动词别名，同 /api/pick/requests）",
                     operation_id="pick_apply_alias")
router.add_api_route("/return", return_by_credential, methods=["POST"],
                     summary="退回登记（动词别名，同 /api/pick/returns）",
                     operation_id="pick_return_alias")
router.add_api_route("/reservation/cancel", cancel_reservation_by_body, methods=["POST"],
                     summary="按 body 中 reservation_id 撤销预留",
                     operation_id="cancel_reservation_by_body")
