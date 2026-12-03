"""核心业务规则（纯函数 + 少量只读 SQL），服务层与演练脚本共用。

规则对应需求：
R1 蜂场间距：同蜂种 >= 2km；意蜂↔中蜂 >= 5km（config.RULES 可调）。
R2 场地总箱数：任意一天同时在放的箱数峰值 <= 蜜源面积 × 每亩核定系数。
R3 打药避让：打药点在场地通报范围内时，防护窗口 [打药前1天, 打药日+药效期]
   内与场地停留区间相交的预约，其蜂农全部收到关蜂门/转场通知。
R4 花期变更：与新花期重叠明显缩水的预约标记为待重新确认。
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Optional

from . import config
from .geo import haversine_km, offset_point


# ---------------------------------------------------------------------------
# 基础日期工具
# ---------------------------------------------------------------------------

def parse_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def interval_overlap(a_start: str | date, a_end: str | date,
                     b_start: str | date, b_end: str | date) -> bool:
    """两个闭区间是否相交。"""
    a_s, a_e = parse_date(a_start), parse_date(a_end)
    b_s, b_e = parse_date(b_start), parse_date(b_end)
    return a_s <= b_e and b_s <= a_e


def overlap_days(a_start: str | date, a_end: str | date,
                 b_start: str | date, b_end: str | date) -> int:
    """两个闭区间相交的天数（不相交为 0）。"""
    a_s, a_e = parse_date(a_start), parse_date(a_end)
    b_s, b_e = parse_date(b_start), parse_date(b_end)
    lo, hi = max(a_s, b_s), min(a_e, b_e)
    return (hi - lo).days + 1 if hi >= lo else 0


def stay_days(entry: str | date, exit_: str | date) -> int:
    return (parse_date(exit_) - parse_date(entry)).days + 1


# ---------------------------------------------------------------------------
# R1 间距规则
# ---------------------------------------------------------------------------

def required_spacing_km(bee_type_a: str, bee_type_b: str) -> float:
    """两类蜂场之间规定的最小间距。意蜂与中蜂混放要求更大间距。"""
    if bee_type_a != bee_type_b:
        return float(config.RULES["min_distance_cross_type_km"])
    return float(config.RULES["min_distance_same_type_km"])


@dataclass
class RuleViolationError(Exception):
    code: str
    message: str
    details: dict[str, Any]

    def __str__(self) -> str:  # pragma: no cover - 调试用
        return f"[{self.code}] {self.message}"


def fetch_placement_neighbors(
    conn: sqlite3.Connection,
    entry: str | date,
    exit_: str | date,
    exclude_reservation_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """一次性取出与给定行程时间重叠、且已有坐标的全部蜂场（供批量点位判定）。"""
    sql = """
        SELECT r.id AS reservation_id, r.beekeeper_id, r.site_id,
               r.entry_date, r.exit_date, r.hives, r.bee_type,
               r.lat, r.lng, r.spot_label,
               b.name AS beekeeper_name, s.name AS site_name
        FROM reservations r
        JOIN beekeepers b ON b.id = r.beekeeper_id
        JOIN sites s ON s.id = r.site_id
        WHERE r.status != 'cancelled'
          AND r.lat IS NOT NULL AND r.lng IS NOT NULL
    """
    params: list[Any] = []
    if exclude_reservation_id:
        sql += " AND r.id != ?"
        params.append(exclude_reservation_id)
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return [r for r in rows
            if interval_overlap(entry, exit_, r["entry_date"], r["exit_date"])]


def conflicts_against(
    neighbors: list[dict[str, Any]],
    lat: float,
    lng: float,
    bee_type: str,
) -> list[dict[str, Any]]:
    """在已取出的邻域蜂场中做间距判定，返回冲突列表（按距离升序）。"""
    conflicts: list[dict[str, Any]] = []
    for row in neighbors:
        dist = haversine_km(lat, lng, row["lat"], row["lng"])
        need = required_spacing_km(bee_type, row["bee_type"])
        if dist + 1e-9 < need:
            conflicts.append({
                "reservation_id": row["reservation_id"],
                "beekeeper_id": row["beekeeper_id"],
                "beekeeper_name": row["beekeeper_name"],
                "site_id": row["site_id"],
                "site_name": row["site_name"],
                "other_bee_type": row["bee_type"],
                "spot_label": row["spot_label"],
                "distance_km": round(dist, 3),
                "required_km": need,
                "entry_date": row["entry_date"],
                "exit_date": row["exit_date"],
            })
    conflicts.sort(key=lambda c: c["distance_km"])
    return conflicts


def first_conflict(
    neighbors: list[dict[str, Any]],
    lat: float,
    lng: float,
    bee_type: str,
) -> Optional[dict[str, Any]]:
    """只需判断是否存在冲突时使用：命中第一个即返回（供自动选点加速）。"""
    for row in neighbors:
        dist = haversine_km(lat, lng, row["lat"], row["lng"])
        need = required_spacing_km(bee_type, row["bee_type"])
        if dist + 1e-9 < need:
            return {
                "reservation_id": row["reservation_id"],
                "beekeeper_name": row["beekeeper_name"],
                "other_bee_type": row["bee_type"],
                "distance_km": round(dist, 3),
                "required_km": need,
            }
    return None


def spacing_conflicts(
    conn: sqlite3.Connection,
    lat: float,
    lng: float,
    bee_type: str,
    entry: str | date,
    exit_: str | date,
    exclude_reservation_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """找出与给定摆放点在行程时间上重叠、且距离小于规定间距的已有蜂场。

    间距校验是全局的：不同场地的蜂场只要时间重叠且坐标过近同样冲突
    （省内跨场地相邻的情形也能拦住）。
    """
    neighbors = fetch_placement_neighbors(
        conn, entry, exit_, exclude_reservation_id)
    return conflicts_against(neighbors, lat, lng, bee_type)


# ---------------------------------------------------------------------------
# R2 箱数上限（按时间轴做事件扫描，求任意一天的在放箱数峰值）
# ---------------------------------------------------------------------------

def peak_concurrent_hives(specs: list[tuple[str | date, str | date, int]]) -> int:
    """给定若干 (进场, 出场, 箱数) 区间，求同期在放箱数的日峰值。

    区间按闭区间处理：进场日 +hives，出场次日 -hives。
    """
    events: list[tuple[int, int]] = []
    for entry, exit_, hives in specs:
        e, x = parse_date(entry), parse_date(exit_)
        events.append((e.toordinal(), int(hives)))
        events.append((x.toordinal() + 1, -int(hives)))
    if not events:
        return 0
    # 同一天先结算离场（负增量在前）再结算进场，逐事件取峰值即可得到当日峰值
    events.sort(key=lambda t: (t[0], t[1]))
    current = peak = 0
    for _, delta in events:
        current += delta
        if current > peak:
            peak = current
    return peak


def site_active_specs(
    conn: sqlite3.Connection,
    site_id: str,
    exclude_reservation_id: Optional[str] = None,
) -> list[tuple[str, str, int]]:
    sql = """
        SELECT entry_date, exit_date, hives FROM reservations
        WHERE site_id = ? AND status != 'cancelled'
    """
    params: list[Any] = [site_id]
    if exclude_reservation_id:
        sql += " AND id != ?"
        params.append(exclude_reservation_id)
    return [(r["entry_date"], r["exit_date"], r["hives"])
            for r in conn.execute(sql, params).fetchall()]


def check_capacity(
    conn: sqlite3.Connection,
    site: sqlite3.Row | dict,
    entry: str | date,
    exit_: str | date,
    hives: int,
    exclude_reservation_id: Optional[str] = None,
) -> dict[str, Any]:
    """校验加入新预约后场地峰值箱数是否超过核定上限，返回峰值信息。"""
    specs = site_active_specs(conn, site["id"], exclude_reservation_id)
    peak_without = peak_concurrent_hives(specs)
    peak_with = peak_concurrent_hives(specs + [(entry, exit_, hives)])
    cap = int(site["capacity_hives"])
    result = {
        "capacity_hives": cap,
        "peak_before": peak_without,
        "peak_after": peak_with,
        "utilization": round(peak_with / cap, 4) if cap else 0.0,
    }
    if peak_with > cap:
        raise RuleViolationError(
            code="CAPACITY_EXCEEDED",
            message=(
                f"场地「{site['name']}」按蜜源面积核定上限为 {cap} 箱，"
                f"该行程加入后同期在放峰值达 {peak_with} 箱，超出 {peak_with - cap} 箱"
            ),
            details=result,
        )
    return result


# ---------------------------------------------------------------------------
# 自动分配蜂场摆放点（网格搜索满足间距的最近点位）
# ---------------------------------------------------------------------------

def candidate_spots(
    lat: float, lng: float,
    step_km: Optional[float] = None,
    radius_km: Optional[float] = None,
) -> list[dict[str, Any]]:
    """以场地中心为圆心生成网格候选点，按距中心由近到远返回。"""
    step = float(config.RULES["spot_grid_step_km"] if step_km is None else step_km)
    radius = float(config.RULES["spot_search_radius_km"] if radius_km is None else radius_km)
    # 经纬度方向上 1 度对应的公里数（用于把公里网格换算成经纬度步长）
    km_per_deg_lat = 111.32
    km_per_deg_lng = 111.32 * math.cos(math.radians(lat))
    dlat_step = step / km_per_deg_lat
    dlng_step = step / km_per_deg_lng
    n = int(math.ceil(radius / step))
    candidates: list[dict[str, Any]] = []
    idx = 0
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            d_north = i * step
            d_east = j * step
            dist = math.hypot(d_north, d_east)
            if dist > radius + 1e-9:
                continue
            cand_lat = lat + i * dlat_step
            cand_lng = lng + j * dlng_step
            candidates.append({
                "lat": round(cand_lat, 6),
                "lng": round(cand_lng, 6),
                "distance_from_center_km": round(dist, 2),
                "spot_label": f"P{idx + 1:03d}",
                "grid": f"E{j:+d}N{i:+d}",
            })
            idx += 1
    candidates.sort(key=lambda c: (c["distance_from_center_km"], c["spot_label"]))
    return candidates


def assign_spot(
    conn: sqlite3.Connection,
    site: sqlite3.Row | dict,
    bee_type: str,
    entry: str | date,
    exit_: str | date,
    exclude_reservation_id: Optional[str] = None,
) -> dict[str, Any]:
    """为预约自动寻找一个满足全部间距约束的摆放点。"""
    neighbors = fetch_placement_neighbors(conn, entry, exit_, exclude_reservation_id)
    for cand in candidate_spots(site["lat"], site["lng"],
                              radius_km=float(site["spot_radius_km"])):
        if first_conflict(neighbors, cand["lat"], cand["lng"], bee_type) is None:
            return cand
    raise RuleViolationError(
        code="NO_COMPLIANT_SPOT",
        message=(
            f"场地「{site['name']}」周边 {site['spot_radius_km']:g} 公里内，"
            f"没有找到满足 {config.RULES['min_distance_cross_type_km' if bee_type == 'zhong' else 'min_distance_same_type_km']:g} 公里间距的空闲摆放点，"
            "请协会扩大摆点范围或调整进出日期"
        ),
        details={"site_id": site["id"], "bee_type": bee_type},
    )


def validate_placement(
    conn: sqlite3.Connection,
    site: sqlite3.Row | dict,
    bee_type: str,
    entry: str | date,
    exit_: str | date,
    lat: Optional[float],
    lng: Optional[float],
    exclude_reservation_id: Optional[str] = None,
) -> dict[str, Any]:
    """预约落位：给了坐标就校验间距，没给就自动分配。返回落位信息。"""
    if lat is not None and lng is not None:
        conflicts = spacing_conflicts(conn, lat, lng, bee_type, entry, exit_,
                                       exclude_reservation_id)
        if conflicts:
            worst = conflicts[0]
            need = worst["required_km"]
            raise RuleViolationError(
                code="SPACING_TOO_CLOSE",
                message=(
                    f"蜂场间距不足：该摆放点与「{worst['beekeeper_name']}」的"
                    f"{config.BEE_TYPE_LABELS.get(worst['other_bee_type'], worst['other_bee_type'])}蜂场"
                    f"（{worst['site_name']}，点位 {worst['spot_label'] or '未编号'}）"
                    f"相距 {worst['distance_km']:.2f} 公里，"
                    f"{'意蜂与中蜂之间' if worst['other_bee_type'] != bee_type else '同蜂种之间'}"
                    f"规定间距不得小于 {need:g} 公里"
                ),
                details={"conflicts": conflicts},
            )
        return {"lat": round(lat, 6), "lng": round(lng, 6),
                "spot_label": None, "distance_from_center_km": round(
                    haversine_km(lat, lng, site["lat"], site["lng"]), 2)}
    return assign_spot(conn, site, bee_type, entry, exit_, exclude_reservation_id)


# ---------------------------------------------------------------------------
# R3 打药计划匹配与避让窗口
# ---------------------------------------------------------------------------

def spray_protection_window(spray_date: str | date, efficacy_days: int) -> tuple[date, date]:
    """返回 (通知窗口起=打药前1天, 窗口止=打药日+药效期)。"""
    d = parse_date(spray_date)
    lead = int(config.RULES["spray_notice_lead_days"])
    return d - timedelta(days=lead), d + timedelta(days=int(efficacy_days))


def match_spray_sites(conn: sqlite3.Connection, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """找出打药计划命中的场地。

    判定：打药点与场地中心距离 <= 打药登记影响半径（即场地周边规定通报范围）。
    命中后，该场地在防护窗口内停留的所有有效预约都要收到通知。
    """
    ws, we = spray_protection_window(plan["spray_date"], plan["efficacy_days"])
    matched: list[dict[str, Any]] = []
    sites = conn.execute("SELECT * FROM sites").fetchall()
    for site in sites:
        dist = haversine_km(plan["lat"], plan["lng"], site["lat"], site["lng"])
        if dist > float(plan["radius_km"]) + 1e-9:
            continue
        reservations = conn.execute(
            """
            SELECT r.*, b.name AS beekeeper_name, b.phone AS beekeeper_phone
            FROM reservations r JOIN beekeepers b ON b.id = r.beekeeper_id
            WHERE r.site_id = ? AND r.status != 'cancelled'
            ORDER BY r.entry_date
            """,
            (site["id"],),
        ).fetchall()
        affected = [
            r for r in reservations
            if interval_overlap(r["entry_date"], r["exit_date"], ws, we)
        ]
        # 最近蜂场摆放点距离（供报告展示，不作为命中条件）
        nearest_spot = None
        for r in affected:
            if r["lat"] is not None:
                d_spot = haversine_km(plan["lat"], plan["lng"], r["lat"], r["lng"])
                if nearest_spot is None or d_spot < nearest_spot["distance_km"]:
                    nearest_spot = {"reservation_id": r["id"],
                                    "beekeeper_name": r["beekeeper_name"],
                                    "distance_km": round(d_spot, 2)}
        matched.append({
            "site_id": site["id"],
            "site_name": site["name"],
            "province": site["province"],
            "distance_to_site_km": round(dist, 2),
            "window_start": ws.isoformat(),
            "window_end": we.isoformat(),
            "affected_reservations": [dict(r) for r in affected],
            "affected_count": len(affected),
            "nearest_spot": nearest_spot,
        })
    matched.sort(key=lambda m: m["distance_to_site_km"])
    return matched


def decide_spray_action(plan: dict[str, Any]) -> str:
    """高毒或长持效期 → 转场；其余 → 关蜂门（关巢门/限飞）。"""
    if plan.get("toxicity") == config.RULES["relocate_toxicity"]:
        return "relocate"
    if int(plan.get("efficacy_days", 0)) >= int(config.RULES["relocate_efficacy_days_min"]):
        return "relocate"
    return "close_hive"


# ---------------------------------------------------------------------------
# R4 花期变更影响判定
# ---------------------------------------------------------------------------

def find_flower_affected(
    conn: sqlite3.Connection,
    site_id: str,
    old_start: str | date,
    old_end: str | date,
    new_start: str | date,
    new_end: str | date,
) -> list[dict[str, Any]]:
    """找出花期调整后需要重新确认的预约。

    判定（满足其一）：
    a) 预约停留区间与新花期的重叠天数 < 停留天数 × 阈值(0.6)；
    b) 与新花期的重叠比与旧花期的重叠减少 >= 缩水天数(3 天)。
    """
    threshold = float(config.RULES["flower_overlap_ratio_threshold"])
    shift = int(config.RULES["flower_overlap_shift_days"])
    rows = conn.execute(
        """
        SELECT r.*, b.name AS beekeeper_name
        FROM reservations r JOIN beekeepers b ON b.id = r.beekeeper_id
        WHERE r.site_id = ? AND r.status IN ('confirmed','pending','reconfirmed')
        ORDER BY r.entry_date
        """,
        (site_id,),
    ).fetchall()
    affected: list[dict[str, Any]] = []
    for r in rows:
        stay = stay_days(r["entry_date"], r["exit_date"])
        old_ov = overlap_days(r["entry_date"], r["exit_date"], old_start, old_end)
        new_ov = overlap_days(r["entry_date"], r["exit_date"], new_start, new_end)
        reasons = []
        if new_ov < stay * threshold:
            reasons.append(f"与新花期仅重叠 {new_ov}/{stay} 天")
        if abs(old_ov - new_ov) >= shift:
            direction = "重叠减少" if new_ov < old_ov else "重叠范围变化"
            reasons.append(f"花期移动后与旧/新花期重叠{direction} {abs(old_ov - new_ov)} 天")
        if reasons:
            affected.append({
                "reservation": dict(r),
                "stay_days": stay,
                "old_overlap_days": old_ov,
                "new_overlap_days": new_ov,
                "reason": "；".join(reasons),
            })
    return affected
