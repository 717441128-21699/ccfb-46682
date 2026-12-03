"""FastAPI 应用：放蜂场地预约与蜂业调度后台接口。

启动：
    python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
交互文档：http://127.0.0.1:8000/docs （Swagger）、/redoc
"""

from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Depends, FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config, report, rules, services
from .database import connect, init_db
from .schemas import (
    BeekeeperCreate,
    DispatchRequest,
    FlowerWindowUpdate,
    ReconfirmRequest,
    ReservationCreate,
    ReservationUpdate,
    SiteCreate,
    SprayPlanCreate,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动即建表（幂等）；数据库路径由 BEE_DB_PATH / config 决定
    init_db()
    yield


app = FastAPI(
    title="放蜂场地预约与蜂业调度服务 API",
    version="1.0.0",
    description=(
        "省蜂农协会跨区域转地放蜂后台：场地登记（蜜源/花期/面积核定箱数上限）、"
        "蜂农行程预约（蜂场间距与容量校验、自动分配摆放点）、"
        "花期变更与预约重新确认、农户/植保站打药计划登记与避让通知调度、"
        "场地占用与逐户通知报表。\n\n"
        "业务规则见 `GET /api/v1/rules` 与仓库 `docs/API.md`。"
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_conn() -> sqlite3.Connection:
    # 建表在应用 lifespan 启动时完成；每个请求开一个短连接
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 异常处理：规则冲突 -> 409，资源不存在 -> 404
# ---------------------------------------------------------------------------

@app.exception_handler(rules.RuleViolationError)
async def rule_violation_handler(request, exc: rules.RuleViolationError):
    return JSONResponse(status_code=409,
                       content={"error": {"code": exc.code, "message": exc.message,
                                          "details": exc.details}})


@app.exception_handler(services.NotFoundError)
async def not_found_handler(request, exc: services.NotFoundError):
    return JSONResponse(status_code=404,
                       content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


# ---------------------------------------------------------------------------
# 基础
# ---------------------------------------------------------------------------

@app.get("/", tags=["基础"])
def root():
    return {
        "service": "放蜂场地预约与蜂业调度服务",
        "version": app.version,
        "docs": "/docs",
        "api_prefix": "/api/v1",
        "health": "/health",
    }


@app.get("/health", tags=["基础"])
def health(conn: sqlite3.Connection = Depends(get_conn)):
    row = conn.execute("SELECT COUNT(*) AS c FROM sites").fetchone()
    return {"status": "ok", "db": str(config.DB_PATH), "sites_registered": row["c"]}


@app.get("/api/v1/rules", tags=["基础"])
def get_rules():
    """回显全省统一的间距、容量系数、通报窗口等规则参数。"""
    return {"rules": config.RULES,
            "nectar_labels": config.NECTAR_LABELS,
            "bee_type_labels": config.BEE_TYPE_LABELS}


@app.get("/api/v1/stats", tags=["基础"])
def stats(conn: sqlite3.Connection = Depends(get_conn)):
    return services.overview_stats(conn)


# ---------------------------------------------------------------------------
# 蜂农
# ---------------------------------------------------------------------------

@app.post("/api/v1/beekeepers", response_model=dict, status_code=201, tags=["蜂农"])
def create_beekeeper(body: BeekeeperCreate, conn: sqlite3.Connection = Depends(get_conn)):
    return services.create_beekeeper(conn, body.model_dump())


@app.get("/api/v1/beekeepers", tags=["蜂农"])
def list_beekeepers(province: Optional[str] = None, bee_type: Optional[str] = None,
                    q: Optional[str] = None, limit: int = Query(500, ge=1, le=2000),
                    offset: int = Query(0, ge=0),
                    conn: sqlite3.Connection = Depends(get_conn)):
    return services.list_beekeepers(conn, province, bee_type, q, limit, offset)


@app.get("/api/v1/beekeepers/{beekeeper_id}", tags=["蜂农"])
def get_beekeeper(beekeeper_id: str, conn: sqlite3.Connection = Depends(get_conn)):
    bk = services.get_beekeeper(conn, beekeeper_id)
    bk["reservations"] = services.list_reservations(conn, beekeeper_id=beekeeper_id)
    bk["notifications"] = services.list_notifications(conn, beekeeper_id=beekeeper_id)
    return bk


# ---------------------------------------------------------------------------
# 场地
# ---------------------------------------------------------------------------

@app.post("/api/v1/sites", response_model=dict, status_code=201, tags=["场地"])
def create_site(body: SiteCreate, conn: sqlite3.Connection = Depends(get_conn)):
    return services.create_site(conn, body.model_dump())


@app.get("/api/v1/sites", tags=["场地"])
def list_sites(province: Optional[str] = None, nectar_type: Optional[str] = None,
               conn: sqlite3.Connection = Depends(get_conn)):
    items = services.list_sites(conn, province, nectar_type)
    return {"items": items, "total": len(items)}


@app.get("/api/v1/sites/{site_id}", tags=["场地"])
def get_site(site_id: str, conn: sqlite3.Connection = Depends(get_conn)):
    site = services.get_site(conn, site_id)
    occ = next(d for d in report.occupancy_data(conn) if d["site"]["id"] == site_id)
    site["current_occupancy"] = {
        "peak_hives": occ["peak_hives"],
        "capacity_hives": occ["site"]["capacity_hives"],
        "utilization": occ["utilization"],
        "reservation_count": len(occ["reservations"]),
    }
    site["reservations"] = occ["reservations"]
    return site


@app.patch("/api/v1/sites/{site_id}/flower-window", tags=["场地", "花期变更"])
def update_flower_window(site_id: str, body: FlowerWindowUpdate,
                         conn: sqlite3.Connection = Depends(get_conn)):
    """协会发布花期调整；系统圈定受影响预约、置为待重新确认并生成通知。"""
    return services.update_flower_window(conn, site_id, body.model_dump())


# ---------------------------------------------------------------------------
# 预约
# ---------------------------------------------------------------------------

@app.post("/api/v1/reservations", response_model=dict, status_code=201, tags=["预约"])
def create_reservation(body: ReservationCreate, conn: sqlite3.Connection = Depends(get_conn)):
    """蜂农预约场地与进出日期。

    - 不传 lat/lng 时由系统在场地周边网格中自动分配满足间距的摆放点；
    - 容量按时间轴同日峰值校验；间距按行程时间重叠 + 蜂种组合校验；
    - 违规返回 409，error.details 给出全部冲突明细。
    """
    return services.create_reservation(conn, body.model_dump())


@app.get("/api/v1/reservations", tags=["预约"])
def list_reservations(site_id: Optional[str] = None, beekeeper_id: Optional[str] = None,
                      status: Optional[str] = None, limit: int = Query(2000, ge=1, le=5000),
                      conn: sqlite3.Connection = Depends(get_conn)):
    items = services.list_reservations(conn, site_id, beekeeper_id, status, limit)
    return {"total": len(items), "items": items}


@app.get("/api/v1/reservations/{reservation_id}", tags=["预约"])
def get_reservation(reservation_id: str, conn: sqlite3.Connection = Depends(get_conn)):
    return services.get_reservation(conn, reservation_id)


@app.patch("/api/v1/reservations/{reservation_id}", tags=["预约"])
def update_reservation(reservation_id: str, body: ReservationUpdate,
                       conn: sqlite3.Connection = Depends(get_conn)):
    return services.update_reservation(
        conn, reservation_id, body.model_dump(exclude_unset=True))


@app.post("/api/v1/reservations/{reservation_id}/reconfirm", tags=["预约", "花期变更"])
def reconfirm_reservation(reservation_id: str, body: ReconfirmRequest,
                          conn: sqlite3.Connection = Depends(get_conn)):
    """蜂农对花期变更做出重新确认：confirm 维持原行程；adjust 改日期（重跑规则）。"""
    return services.reconfirm_reservation(
        conn, reservation_id, action=body.action,
        entry_date=body.entry_date, exit_date=body.exit_date, note=body.note,
        event_date=body.event_date)


# ---------------------------------------------------------------------------
# 打药计划与通知
# ---------------------------------------------------------------------------

@app.post("/api/v1/spray-plans", response_model=dict, status_code=201, tags=["打药计划"])
def create_spray_plan(body: SprayPlanCreate, conn: sqlite3.Connection = Depends(get_conn)):
    """农户/植保站登记打药计划；立即匹配场地并生成避让通知（待调度送达）。"""
    return services.create_spray_plan(conn, body.model_dump())


@app.get("/api/v1/spray-plans", tags=["打药计划"])
def list_spray_plans(conn: sqlite3.Connection = Depends(get_conn)):
    items = services.list_spray_plans(conn)
    return {"total": len(items), "items": items}


@app.get("/api/v1/spray-plans/{plan_id}", tags=["打药计划"])
def get_spray_plan(plan_id: str, conn: sqlite3.Connection = Depends(get_conn)):
    plan = services.get_spray_plan(conn, plan_id)
    plan["matches"] = rules.match_spray_sites(conn, plan)
    plan["action"] = rules.decide_spray_action(plan)
    return plan


@app.get("/api/v1/notifications", tags=["通知"])
def list_notifications(beekeeper_id: Optional[str] = None, kind: Optional[str] = None,
                       status: Optional[str] = None, limit: int = Query(5000, ge=1, le=20000),
                       conn: sqlite3.Connection = Depends(get_conn)):
    items = services.list_notifications(conn, beekeeper_id, kind, status, limit)
    return {"total": len(items), "items": items}


@app.post("/api/v1/notifications/dispatch", tags=["通知调度"])
def dispatch_notifications(body: DispatchRequest, conn: sqlite3.Connection = Depends(get_conn)):
    """模拟每日调度：发送 notify_date <= as_of 的待发通知（生产环境由定时任务调用）。"""
    return services.dispatch_due(conn, body.as_of)


# ---------------------------------------------------------------------------
# 报表
# ---------------------------------------------------------------------------

@app.get("/api/v1/reports/occupancy", tags=["报表"])
def report_occupancy(conn: sqlite3.Connection = Depends(get_conn)):
    return {"items": report.occupancy_data(conn)}


@app.get("/api/v1/reports/notifications", tags=["报表"])
def report_notifications(conn: sqlite3.Connection = Depends(get_conn)):
    beekeepers, groups = report.notification_roster_data(conn)
    return {
        "beekeepers": beekeepers,
        "notifications_by_beekeeper": {k: v for k, v in groups.items()},
    }


@app.get("/api/v1/audit-logs", tags=["审计"])
def audit_logs(limit: int = Query(200, ge=1, le=2000),
                conn: sqlite3.Connection = Depends(get_conn)):
    rows = conn.execute(
        "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"total": len(rows), "items": [dict(r) for r in rows]}
