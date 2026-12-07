"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.elevator import ElevatorService
from app.services.plan import PlanService
from app.services.repair import RepairService
from app.services.part import PartService
from app.services.planpart import PlanPartService
from app.services.reservation import ReservationService
from app.services.pickrequest import PickRequestService
from app.services.pickrecord import PickRecordService
from app.services.partreturn import PartReturnService
from app.services.workstart import WorkStartService
from app.services.picklist import PickListService
from app.services.annual import AnnualService
from app.services.rescue import RescueService
from app.services.contract import ContractService
from app.services.dispatch import DispatchService
from app.services.endpoint import EndpointService
from app.services.route import RouteService
from app.services.lease import LeaseService
from app.services.retry import RetryService
from app.services.callback import CallbackService
from app.services.quota import QuotaService
from app.services.supervise import SuperviseService
from app.services.satisfy import SatisfyService
from app.services.blacklist import BlacklistService
from app.services.stats import StatsService
from app.services.audit import AuditService
from app.services.runtime import RuntimeService

_plan_part = PlanPartService()
_reservation = ReservationService()
_pick_request = PickRequestService()
_pick_record = PickRecordService()
_part_return = PartReturnService()
_work_start = WorkStartService()

SERVICES: dict[str, BaseModuleService] = {
    "elevator": ElevatorService(),
    "plan": PlanService(),
    "repair": RepairService(),
    "part": PartService(),
    "planpart": _plan_part,
    "reservation": _reservation,
    "pickrequest": _pick_request,
    "pickrecord": _pick_record,
    "partreturn": _part_return,
    "workstart": _work_start,
    "picklist": PickListService(),
    "annual": AnnualService(),
    "rescue": RescueService(),
    "contract": ContractService(),
    "dispatch": DispatchService(),
    "endpoint": EndpointService(),
    "route": RouteService(),
    "lease": LeaseService(),
    "retry": RetryService(),
    "callback": CallbackService(),
    "quota": QuotaService(),
    "supervise": SuperviseService(),
    "satisfy": SatisfyService(),
    "blacklist": BlacklistService(),
    "stats": StatsService(),
    "audit": AuditService(),
    "runtime": RuntimeService(),
}

# 同一领域对象的复数/连字符/常见命名别名，全部指向同一存储与业务逻辑。
SERVICES.update(
    {
        "plan-parts": _plan_part,
        "planmaterial": _plan_part,
        "plan-material": _plan_part,
        "material": _plan_part,
        "reservations": _reservation,
        "reserve": _reservation,
        "pick-request": _pick_request,
        "pick-requests": _pick_request,
        "pickrequests": _pick_request,
        "pickorder": _pick_request,
        "pick-orders": _pick_request,
        "requisition": _pick_request,
        "pick-record": _pick_record,
        "pick-records": _pick_record,
        "pickrecords": _pick_record,
        "picking": _pick_record,
        "pick": _pick_record,
        "part-return": _part_return,
        "part-returns": _part_return,
        "returns": _part_return,
        "return-records": _part_return,
        "work-start": _work_start,
        "work-starts": _work_start,
        "workstart-records": _work_start,
        "pick-list": SERVICES["picklist"],
        "pick-view": SERVICES["picklist"],
    }
)


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
