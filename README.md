# 电梯安全监察调度服务

接收电梯档案、维保计划与故障处置请求，分配可过期的安全监察租约并核对回执。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 领件视图与维保齐件核验

配件记录（`part`）只登记现有量；领件模块在此基础上提供供班组核验承诺的**可领清单**与完整领件链路。规格身份为「配件名称 + 规格型号 + 适用机型」三元组，同名不同规格分别核算，清单按适用机型分组并标注机型。

可领口径：`可领数量 = 在库数量（part.现有数量，领件扣减/退回回补）− 未领取预留余量`。

种子场景内置两只同型滚轮（`滚轮 Φ70×17-6201RS / 日立HGP`，在库 2），其中一只被老工单 `WO-20251120-007` 的预留 `YL-20251120-001` 占用，新计划 `plan=4`（厅门滚轮更换）需求 2 只，因此初始可领为 1；撤销该预留后可领恢复为 2。另有同名异规格 `滚轮 Φ62×16-6202RS / 通力MiniSpace` 对应计划 5。

主要接口（均在 `/docs` 可见）：

```sh
# 领件视图：?plan_id=4 附带计划需求与凭据覆盖；?model= 按机型过滤
curl http://127.0.0.1:8000/api/pick/view?plan_id=4
curl http://127.0.0.1:8000/api/pick/plans/4/checklist
curl http://127.0.0.1:8000/api/pick/plans/4/coverage

# 班组对同一维保计划只提交一次「按可供情况」申请；重复提交返回原申请、原数量与原凭据（幂等）
curl -X POST http://127.0.0.1:8000/api/pick/requests \
  -H 'Content-Type: application/json' \
  -d '{"plan_id":4,"班组":"恒隆物业维保班组","领用人":"王强"}'

# 仓库可先为申请保住当时可领量（先保一只、后续补领）
curl -X POST http://127.0.0.1:8000/api/pick/requests/1/hold

# 正式领件/补领并出具领件凭据；不传 items 时按当时实际可用量发齐（不超过申请量）
curl -X POST http://127.0.0.1:8000/api/pick/issue \
  -H 'Content-Type: application/json' -d '{"request_id":1}'
curl -X POST http://127.0.0.1:8000/api/pick/issue \
  -H 'Content-Type: application/json' -d '{"request_id":1,"领取方式":"补领","items":[{"规格型号":"Φ70×17-6201RS","数量":1}]}'

# 预留登记与撤销：撤销未领取预留立即恢复可领；已全部领取的预留须走退回
curl -X POST http://127.0.0.1:8000/api/pick/reservations \
  -H 'Content-Type: application/json' -d '{"来源单号":"WO-NEW","items":[{"配件名称":"滚轮","规格型号":"Φ70×17-6201RS","适用机型":"日立HGP","数量":1}]}'
curl -X POST http://127.0.0.1:8000/api/pick/reservations/1/cancel

# 已领走部件凭退回记录重新计入可领（扣减凭据覆盖）
curl -X POST http://127.0.0.1:8000/api/pick/records/1/return \
  -H 'Content-Type: application/json' -d '{"退回人":"王强","原因":"退回"}'

# 正式领件后登记开工
curl -X POST http://127.0.0.1:8000/api/pick/plans/4/start -H 'Content-Type: application/json' -d '{"负责人":"王强"}'

# 提交维保计划：核验领件凭据（扣退回）覆盖所需规格数量；缺件返回 ok=false 且计划维持待确认
curl -X POST http://127.0.0.1:8000/api/pick/plans/4/confirm
curl -X POST http://127.0.0.1:8000/api/plan/4/actions \
  -H 'Content-Type: application/json' -d '{"action":"提交维保计划"}'
```

支持的领用方式：`按可供情况`（班组唯一使用的方式，不事先预留、不柜台即办）、`事先预留`（提交即生成预留）、`柜台即办`（提交即出库），三者均已授权。新实体同时接入通用资源路由：`/api/planpart`（计划用料）、`/api/reservation`（预留）、`/api/pickrequest`（领件申请）、`/api/pickrecord`（领件凭据）、`/api/partreturn`（退回）、`/api/workstart`（开工登记），并提供 `/api/picklist` 可领清单列表与复数/连字符别名（如 `/api/pick-requests`、`/api/reservations`、`/api/pick-view`）。验收测试见 `backend/tests/test_pick_workflow.py`。
