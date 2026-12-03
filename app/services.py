"""服务层：在 SQLite 之上实现全部业务用例。

FastAPI 路由与演练脚本（经 HTTP TestClient）都调用这里的函数，
保证演练跑到的就是接口背后的同一套逻辑。
"""

from __future__ import annotations

import math
import sqlite3
from datetime import date, datetime
from typing import Any, Mapping, Optional

from . import config, rules


class NotFoundError(Exception):
    """资源不存在，路由映射为 404。"""


# ---------------------------------------------------------------------------
# 通用辅助
# ---------------------------------------------------------------------------

def _iso(value: Any) -> Optional[str]:
    """把 date/datetime/字符串统一成 SQLite 可存的 ISO 字符串。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
    return dict(row) if row is not None else None


def next_code(conn: sqlite3.Connection, table: str, column: str,
              prefix: str, width: int) -> str:
    """生成 prefix + 定宽序号的业务编号（取现有最大序号 +1）。"""
    like = f"{prefix}%"
    cut = len(prefix) + 1
    row = conn.execute(
        f"SELECT {column} AS c FROM {table} WHERE {column} LIKE ? "
        f"ORDER BY CAST(SUBSTR({column}, {cut}) AS INTEGER) DESC LIMIT 1",
        (like,),
    ).fetchone()
    n = 1
    if row and row["c"]:
        tail = row["c"][len(prefix):]
        if tail.isdigit():
            n = int(tail) + 1
    return f"{prefix}{n:0{width}d}"


def audit(conn: sqlite3.Connection, action: str, ok: bool,
          actor: str = "api", target_type: str = "", target_id: str = "",
          detail: str = "") -> None:
    conn.execute(
        "INSERT INTO audit_log(actor, action, target_type, target_id, ok, detail) "
        "VALUES (?,?,?,?,?,?)",
        (actor, action, target_type, target_id, 1 if ok else 0, detail[:1000]),
    )


def get_beekeeper(conn: sqlite3.Connection, beekeeper_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM beekeepers WHERE id = ?", (beekeeper_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"蜂农 {beekeeper_id} 不存在")
    return dict(row)


def get_site(conn: sqlite3.Connection, site_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"场地 {site_id} 不存在")
    return dict(row)


def get_reservation(conn: sqlite3.Connection, reservation_id: str) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT r.*, b.name AS beekeeper_name, b.phone AS beekeeper_phone,
               b.province AS beekeeper_province,
               s.name AS site_name, s.province AS site_province,
               s.nectar_type
        FROM reservations r
        JOIN beekeepers b ON b.id = r.beekeeper_id
        JOIN sites s ON s.id = r.site_id
        WHERE r.id = ?
        """,
        (reservation_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"预约 {reservation_id} 不存在")
    return dict(row)


# ---------------------------------------------------------------------------
# 蜂农
# ---------------------------------------------------------------------------

def create_beekeeper(conn: sqlite3.Connection, data: Mapping[str, Any],
                     actor: str = "api") -> dict[str, Any]:
    bid = data.get("id") or next_code(conn, "beekeepers", "id", "BK", 3)
    if conn.execute("SELECT 1 FROM beekeepers WHERE id = ?", (bid,)).fetchone():
        raise rules.RuleViolationError(
            code="DUPLICATE_ID", message=f"蜂农编号 {bid} 已存在", details={"id": bid})
    conn.execute(
        "INSERT INTO beekeepers(id, name, phone, province, county, bee_type, hive_count) "
        "VALUES (?,?,?,?,?,?,?)",
        (bid, data["name"], data.get("phone"), data["province"], data.get("county"),
         data["bee_type"], int(data["hive_count"])),
    )
    audit(conn, "create_beekeeper", True, actor, "beekeeper", bid,
          f"{data['name']} {config.BEE_TYPE_LABELS[data['bee_type']]} "
          f"{data['hive_count']}箱 属{data['province']}")
    conn.commit()
    return get_beekeeper(conn, bid)


def list_beekeepers(conn: sqlite3.Connection, province: Optional[str] = None,
                     bee_type: Optional[str] = None, q: Optional[str] = None,
                     limit: int = 500, offset: int = 0) -> dict[str, Any]:
    where, params = [], []
    if province:
        where.append("province = ?"); params.append(province)
    if bee_type:
        where.append("bee_type = ?"); params.append(bee_type)
    if q:
        where.append("(name LIKE ? OR id LIKE ? OR phone LIKE ?)")
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) AS c FROM beekeepers {clause}", params).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM beekeepers {clause} ORDER BY id LIMIT ? OFFSET ?",
        params + [limit, offset],
    ).fetchall()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# 场地
# ---------------------------------------------------------------------------

def create_site(conn: sqlite3.Connection, data: Mapping[str, Any],
                actor: str = "association") -> dict[str, Any]:
    sid = data.get("id") or next_code(conn, "sites", "id", "ST", 2)
    if conn.execute("SELECT 1 FROM sites WHERE id = ?", (sid,)).fetchone():
        raise rules.RuleViolationError(
            code="DUPLICATE_ID", message=f"场地编号 {sid} 已存在", details={"id": sid})
    nectar = data["nectar_type"]
    coef = data.get("hives_per_mu")
    if coef is None:
        coef = float(config.RULES["hives_per_mu"][nectar])
    area = float(data["area_mu"])
    capacity = int(math.floor(area * float(coef) + 1e-9))
    conn.execute(
        """
        INSERT INTO sites(id, name, province, city, county, lat, lng, nectar_type,
                          area_mu, hives_per_mu, capacity_hives, spot_radius_km,
                          buffer_km, flower_start, flower_end, season_year, remark)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (sid, data["name"], data["province"], data.get("city"), data.get("county"),
         float(data["lat"]), float(data["lng"]), nectar, area, float(coef), capacity,
         float(data.get("spot_radius_km", 10.0)), float(data.get("buffer_km", 5.0)),
         _iso(data["flower_start"]), _iso(data["flower_end"]),
         int(data.get("season_year", 2027)), data.get("remark")),
    )
    audit(conn, "create_site", True, actor, "site", sid,
          f"{data['name']} {config.NECTAR_LABELS[nectar]} 面积{area:g}亩 "
          f"核定上限{capacity}箱 花期{_iso(data['flower_start'])}~{_iso(data['flower_end'])}")
    conn.commit()
    return get_site(conn, sid)


def list_sites(conn: sqlite3.Connection, province: Optional[str] = None,
               nectar_type: Optional[str] = None) -> list[dict[str, Any]]:
    where, params = [], []
    if province:
        where.append("province = ?"); params.append(province)
    if nectar_type:
        where.append("nectar_type = ?"); params.append(nectar_type)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM sites {clause} ORDER BY flower_start, id", params).fetchall()]


def update_flower_window(conn: sqlite3.Connection, site_id: str,
                         data: Mapping[str, Any], actor: str = "association") -> dict[str, Any]:
    """协会调整花期：更新场地花期，圈定受影响预约并生成重新确认通知。"""
    site = get_site(conn, site_id)
    new_start = _iso(data["flower_start"])
    new_end = _iso(data["flower_end"])
    reason = data["reason"]
    announce = _iso(data.get("announce_date") or date.today())

    affected = rules.find_flower_affected(
        conn, site_id, site["flower_start"], site["flower_end"], new_start, new_end)

    conn.execute(
        "UPDATE sites SET flower_start=?, flower_end=?, updated_at=datetime('now','localtime') "
        "WHERE id=?",
        (new_start, new_end, site_id),
    )

    notice_ids: list[str] = []
    for item in affected:
        r = item["reservation"]
        rid = r["id"]
        conn.execute(
            "UPDATE reservations SET status='pending', updated_at=datetime('now','localtime') WHERE id=?",
            (rid,),
        )
        nid = next_code(conn, "notifications", "id", "NT", 6)
        title = f"【花期变更·请重新确认】{site['name']}花期调整"
        body = (
            f"协会公告：{site['name']}（{site['province']}）预计花期由 "
            f"{site['flower_start']} ~ {site['flower_end']} 调整为 {new_start} ~ {new_end}"
            f"（原因：{reason}，公告日 {announce}）。\n"
            f"您的预约 {rid}（{r['entry_date']} ~ {r['exit_date']}，{r['hives']} 箱"
            f"{'意蜂' if r['bee_type'] == 'yi' else '中蜂'}）{item['reason']}，"
            f"请在收到通知后尽快在系统中确认：行程不变请选择「确认原行程」；"
            f"需跟随花期调整请选择「调整日期」并填写新的进出日期。"
        )
        dedup = f"flower:{site_id}:{new_start}:{rid}"
        conn.execute(
            """
            INSERT INTO notifications(id, beekeeper_id, reservation_id, site_id, kind,
                                      title, body, action, event_date, notify_date,
                                      status, channel, dedup_key)
            VALUES (?,?,?,?,?,?,?,?,?,?, 'pending', '短信+APP推送', ?)
            """,
            (nid, r["beekeeper_id"], rid, site_id, "flower_change", title, body,
             "reconfirm", announce, announce, dedup),
        )
        notice_ids.append(nid)

    audit(conn, "update_flower_window", True, actor, "site", site_id,
          f"{site['flower_start']}~{site['flower_end']} -> {new_start}~{new_end}；"
          f"受影响预约 {len(affected)} 笔，通知 {len(notice_ids)} 条；原因：{reason}")
    conn.commit()

    return {
        "site_id": site_id,
        "site_name": site["name"],
        "old_window": {"flower_start": site["flower_start"], "flower_end": site["flower_end"]},
        "new_window": {"flower_start": new_start, "flower_end": new_end},
        "reason": reason,
        "announce_date": announce,
        "affected_count": len(affected),
        "affected": [
            {
                "reservation_id": it["reservation"]["id"],
                "beekeeper_id": it["reservation"]["beekeeper_id"],
                "beekeeper_name": it["reservation"]["beekeeper_name"],
                "entry_date": it["reservation"]["entry_date"],
                "exit_date": it["reservation"]["exit_date"],
                "hives": it["reservation"]["hives"],
                "reason": it["reason"],
            }
            for it in affected
        ],
        "notification_ids": notice_ids,
    }


# ---------------------------------------------------------------------------
# 预约
# ---------------------------------------------------------------------------

def create_reservation(conn: sqlite3.Connection, data: Mapping[str, Any],
                       actor: str = "beekeeper") -> dict[str, Any]:
    bk = get_beekeeper(conn, data["beekeeper_id"])
    site = get_site(conn, data["site_id"])
    entry = _iso(data["entry_date"])
    exit_ = _iso(data["exit_date"])
    if rules.parse_date(exit_) < rules.parse_date(entry):
        raise rules.RuleViolationError(
            code="INVALID_DATE_RANGE", message="出场日期不能早于进场日期",
            details={"entry_date": entry, "exit_date": exit_})

    hives = int(data.get("hives") or bk["hive_count"])
    if hives <= 0:
        raise rules.RuleViolationError(code="INVALID_HIVES", message="箱数必须为正整数",
                                      details={"hives": hives})

    # R2 箱数上限（时间轴峰值校验）
    capacity_info = rules.check_capacity(conn, site, entry, exit_, hives)

    # R1 间距校验 / 自动分配点位
    lat = data.get("lat")
    lng = data.get("lng")
    placement = rules.validate_placement(
        conn, site, bk["bee_type"], entry, exit_,
        None if lat is None else float(lat), None if lng is None else float(lng),
    )

    rid = next_code(conn, "reservations", "id", "RS", 6)
    conn.execute(
        """
        INSERT INTO reservations(id, beekeeper_id, site_id, entry_date, exit_date,
                                 hives, bee_type, lat, lng, spot_label, status, note)
        VALUES (?,?,?,?,?,?,?,?,?,?, 'confirmed', ?)
        """,
        (rid, bk["id"], site["id"], entry, exit_, hives, bk["bee_type"],
         placement["lat"], placement["lng"], placement.get("spot_label"),
         data.get("note")),
    )
    audit(conn, "create_reservation", True, actor, "reservation", rid,
          f"{bk['name']}({bk['id']},{config.BEE_TYPE_LABELS[bk['bee_type']]}) "
          f"-> {site['name']}({site['id']}) {entry}~{exit_} {hives}箱 "
          f"点位{placement.get('spot_label') or '指定坐标'} "
          f"峰值{capacity_info['peak_after']}/{capacity_info['capacity_hives']}")
    conn.commit()

    result = get_reservation(conn, rid)
    result["capacity_check"] = capacity_info
    result["placement"] = placement
    return result


def list_reservations(conn: sqlite3.Connection, site_id: Optional[str] = None,
                      beekeeper_id: Optional[str] = None, status: Optional[str] = None,
                      limit: int = 2000) -> list[dict[str, Any]]:
    where, params = [], []
    if site_id:
        where.append("r.site_id = ?"); params.append(site_id)
    if beekeeper_id:
        where.append("r.beekeeper_id = ?"); params.append(beekeeper_id)
    if status:
        where.append("r.status = ?"); params.append(status)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(
        """
        SELECT r.*, b.name AS beekeeper_name, b.phone AS beekeeper_phone,
               b.province AS beekeeper_province,
               s.name AS site_name, s.province AS site_province, s.nectar_type
        FROM reservations r
        JOIN beekeepers b ON b.id = r.beekeeper_id
        JOIN sites s ON s.id = r.site_id
        {clause} ORDER BY r.entry_date, r.id LIMIT ?
        """.format(clause=clause),
        params + [limit],
    ).fetchall()
    return [dict(r) for r in rows]


def update_reservation(conn: sqlite3.Connection, rid: str,
                       data: Mapping[str, Any], actor: str = "beekeeper") -> dict[str, Any]:
    """修改预约日期/箱数/坐标，修改后重新跑容量与间距校验。"""
    r = get_reservation(conn, rid)
    bk = get_beekeeper(conn, r["beekeeper_id"])
    site = get_site(conn, r["site_id"])

    entry = _iso(data.get("entry_date") or r["entry_date"])
    exit_ = _iso(data.get("exit_date") or r["exit_date"])
    hives = int(data.get("hives") or r["hives"])
    lat = data.get("lat", r["lat"])
    lng = data.get("lng", r["lng"])
    note = data.get("note", r["note"])

    capacity_info = rules.check_capacity(conn, site, entry, exit_, hives,
                                         exclude_reservation_id=rid)
    placement = rules.validate_placement(
        conn, site, r["bee_type"], entry, exit_,
        None if lat is None else float(lat), None if lng is None else float(lng),
        exclude_reservation_id=rid,
    )
    conn.execute(
        """
        UPDATE reservations SET entry_date=?, exit_date=?, hives=?, lat=?, lng=?,
               spot_label=?, note=?, status='confirmed',
               updated_at=datetime('now','localtime')
        WHERE id=?
        """,
        (entry, exit_, hives, placement["lat"], placement["lng"],
         placement.get("spot_label") or r["spot_label"], note, rid),
    )
    audit(conn, "update_reservation", True, actor, "reservation", rid,
          f"改期/改点 -> {entry}~{exit_} {hives}箱 点位{placement.get('spot_label')}")
    conn.commit()
    result = get_reservation(conn, rid)
    result["capacity_check"] = capacity_info
    result["placement"] = placement
    return result


def reconfirm_reservation(conn: sqlite3.Connection, rid: str,
                          action: str = "confirm",
                          entry_date: Any = None, exit_date: Any = None,
                          note: Optional[str] = None,
                          event_date: Any = None,
                          actor: str = "beekeeper") -> dict[str, Any]:
    """蜂农对花期变更后的预约做重新确认；adjust 时按新日期重跑规则校验。"""
    r = get_reservation(conn, rid)
    if action == "adjust":
        new_entry = _iso(entry_date)
        new_exit = _iso(exit_date)
        if not new_entry or not new_exit:
            raise rules.RuleViolationError(
                code="INVALID_DATE_RANGE", message="调整日期必须同时给出新的进出日期",
                details={})
        updated = update_reservation(
            conn, rid,
            {"entry_date": new_entry, "exit_date": new_exit, "note": note},
            actor=actor)
        # 经“花期变更重新确认”流程改期的，状态应为已重新确认（通用 PATCH 会置 confirmed）
        conn.execute(
            "UPDATE reservations SET status='reconfirmed', "
            "updated_at=datetime('now','localtime') WHERE id=?", (rid,))
        updated = get_reservation(conn, rid)
    else:
        conn.execute(
            "UPDATE reservations SET status='reconfirmed', "
            "updated_at=datetime('now','localtime') WHERE id=?", (rid,))
        updated = get_reservation(conn, rid)

    notify_date = _iso(event_date) or date.today().isoformat()
    # 重确认回执通知（幂等：一笔预约一张回执）
    exists = conn.execute(
        "SELECT 1 FROM notifications WHERE dedup_key=?",
        (f"receipt:reconfirm:{rid}",),
    ).fetchone()
    receipt_id = None
    if not exists:
        receipt_id = next_code(conn, "notifications", "id", "NT", 6)
        action_text = ("按新花期调整为 "
                       f"{updated['entry_date']} ~ {updated['exit_date']}") if action == "adjust" \
            else f"确认维持原行程 {updated['entry_date']} ~ {updated['exit_date']}"
        body = (f"您对预约 {rid}（{updated['site_name']}）的花期变更已完成重新确认："
                f"{action_text}，{updated['hives']} 箱蜂场摆放点 "
                f"{updated['spot_label'] or '（指定坐标）'} 保持有效。")
        conn.execute(
            """
            INSERT INTO notifications(id, beekeeper_id, reservation_id, site_id, kind,
                                      title, body, action, event_date, notify_date,
                                      status, channel, dedup_key)
            VALUES (?,?,?,?, 'receipt', ?, ?, 'info', ?, ?, 'pending', '短信+APP推送', ?)
            """,
            (receipt_id, r["beekeeper_id"], rid, r["site_id"],
             f"【重新确认回执】预约 {rid} 已确认", body, notify_date, notify_date,
             f"receipt:reconfirm:{rid}"),
        )
    audit(conn, "reconfirm_reservation", True, actor, "reservation", rid,
          f"action={action} {updated['entry_date']}~{updated['exit_date']}")
    conn.commit()
    return {"reservation": get_reservation(conn, rid), "action": action,
            "receipt_notification_id": receipt_id}


# ---------------------------------------------------------------------------
# 打药计划与避让通知
# ---------------------------------------------------------------------------

def _spray_notification_text(plan: Mapping[str, Any], match: Mapping[str, Any],
                             r: Mapping[str, Any], action: str,
                             ws: date, we: date) -> tuple[str, str]:
    toxicity_label = {"low": "低毒", "medium": "中毒", "high": "高毒"}[plan["toxicity"]]
    action_text = (
        "【转场避让】该计划为高毒/长持效期农药，建议您在防护窗口开始前（打药前一天）"
        "将蜂群转往安全场地，或与协会联系协调邻近备用场地；转场途中注意蜂群通风。"
        if action == "relocate"
        else
        "【关蜂门避让】请在打药当日清晨关闭巢门（或收紧巢门），待施药结束、"
        "药液沉降后（一般傍晚）再开窗放蜂；药效期内减少蜜蜂飞出，"
        "保证场内清洁饮水与糖浆补饲，切勿在打药区附近放蜂。"
    )
    title = (f"【打药避让·{'转场' if action == 'relocate' else '关蜂门'}】"
             f"{match['site_name']}周边 {plan['spray_date']} 打药")
    body = (
        f"{plan.get('reporter_name')}（{('植保站' if plan['reporter_kind'] == 'plant_protection' else '农户')}）"
        f"登记：{plan.get('province') or ''}{plan.get('county') or ''}"
        f"{plan['crop']}计划于 {plan['spray_date']} 施用「{plan['pesticide']}」"
        f"（{toxicity_label}，持效 {plan['efficacy_days']} 天，影响半径 {plan['radius_km']:g} 公里），"
        f"打药点距场地「{match['site_name']}」中心约 {match['distance_to_site_km']} 公里。\n"
        f"避让防护窗口：{ws.isoformat()}（打药前一天）至 {we.isoformat()}（药效期结束）。\n"
        f"您的预约 {r['id']}（{r['entry_date']} ~ {r['exit_date']}，{r['hives']} 箱）"
        f"在该场地内，{action_text}"
    )
    return title, body


def create_spray_plan(conn: sqlite3.Connection, data: Mapping[str, Any],
                      actor: str = "farmer") -> dict[str, Any]:
    pid = data.get("id") or next_code(conn, "spray_plans", "id", "SP", 3)
    if conn.execute("SELECT 1 FROM spray_plans WHERE id = ?", (pid,)).fetchone():
        raise rules.RuleViolationError(
            code="DUPLICATE_ID", message=f"打药计划编号 {pid} 已存在", details={"id": pid})

    plan = {k: (_iso(v) if k in ("spray_date", "registered_at") else v)
            for k, v in dict(data).items()}
    conn.execute(
        """
        INSERT INTO spray_plans(id, reporter_kind, reporter_name, phone, province, county,
                                crop, pesticide, toxicity, spray_date, efficacy_days,
                                radius_km, lat, lng, registered_at, note)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (pid, plan["reporter_kind"], plan["reporter_name"], plan.get("phone"),
         plan.get("province"), plan.get("county"), plan["crop"], plan["pesticide"],
         plan.get("toxicity", "medium"), plan["spray_date"], int(plan["efficacy_days"]),
         float(plan["radius_km"]), float(plan["lat"]), float(plan["lng"]),
         plan.get("registered_at") or date.today().isoformat(), plan.get("note")),
    )

    matches = rules.match_spray_sites(conn, plan)
    action = rules.decide_spray_action(plan)
    ws, we = rules.spray_protection_window(plan["spray_date"], plan["efficacy_days"])

    notice_ids: list[str] = []
    for match in matches:
        for r in match["affected_reservations"]:
            dedup = f"spray:{pid}:{r['id']}"
            if conn.execute("SELECT 1 FROM notifications WHERE dedup_key=?", (dedup,)).fetchone():
                continue
            nid = next_code(conn, "notifications", "id", "NT", 6)
            title, body = _spray_notification_text(plan, match, r, action, ws, we)
            conn.execute(
                """
                INSERT INTO notifications(id, beekeeper_id, reservation_id, site_id,
                                          spray_plan_id, kind, title, body, action,
                                          event_date, window_start, window_end,
                                          notify_date, status, channel, dedup_key)
                VALUES (?,?,?,?,?, 'spray_avoid', ?, ?, ?, ?, ?, ?, ?, 'pending',
                        '短信+APP推送', ?)
                """,
                (nid, r["beekeeper_id"], r["id"], match["site_id"], pid,
                 title, body, action, plan["spray_date"], ws.isoformat(), we.isoformat(),
                 ws.isoformat(), dedup),
            )
            notice_ids.append(nid)

    affected_farmers = {r["beekeeper_id"] for m in matches
                        for r in m["affected_reservations"]}
    audit(conn, "create_spray_plan", True, actor, "spray_plan", pid,
          f"{plan['reporter_name']} {plan['crop']} {plan['pesticide']} "
          f"{plan['spray_date']}；命中场地 {len(matches)} 块，"
          f"涉及蜂农 {len(affected_farmers)} 户，生成通知 {len(notice_ids)} 条")
    conn.commit()

    return {
        "plan": get_spray_plan(conn, pid),
        "action": action,
        "protection_window": {"start": ws.isoformat(), "end": we.isoformat()},
        "matched_sites": [
            {k: v for k, v in m.items() if k != "affected_reservations"} |
            {"affected_reservations": [
                {"reservation_id": r["id"], "beekeeper_id": r["beekeeper_id"],
                 "beekeeper_name": r["beekeeper_name"], "hives": r["hives"],
                 "entry_date": r["entry_date"], "exit_date": r["exit_date"]}
                for r in m["affected_reservations"]]}
            for m in matches
        ],
        "matched_site_count": len(matches),
        "affected_beekeeper_count": len(affected_farmers),
        "notification_ids": notice_ids,
        "notification_count": len(notice_ids),
    }


def get_spray_plan(conn: sqlite3.Connection, pid: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM spray_plans WHERE id=?", (pid,)).fetchone()
    if row is None:
        raise NotFoundError(f"打药计划 {pid} 不存在")
    return dict(row)


def list_spray_plans(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM spray_plans ORDER BY spray_date, id").fetchall()]


# ---------------------------------------------------------------------------
# 通知与调度
# ---------------------------------------------------------------------------

def list_notifications(conn: sqlite3.Connection, beekeeper_id: Optional[str] = None,
                       kind: Optional[str] = None, status: Optional[str] = None,
                       limit: int = 5000) -> list[dict[str, Any]]:
    where, params = [], []
    if beekeeper_id:
        where.append("n.beekeeper_id = ?"); params.append(beekeeper_id)
    if kind:
        where.append("n.kind = ?"); params.append(kind)
    if status:
        where.append("n.status = ?"); params.append(status)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(
        f"""
        SELECT n.*, b.name AS beekeeper_name, b.phone AS beekeeper_phone,
               b.bee_type AS bee_type, b.province AS beekeeper_province,
               s.name AS site_name
        FROM notifications n
        JOIN beekeepers b ON b.id = n.beekeeper_id
        LEFT JOIN sites s ON s.id = n.site_id
        {clause} ORDER BY n.notify_date, n.id LIMIT ?
        """,
        params + [limit],
    ).fetchall()
    return [dict(r) for r in rows]


def dispatch_due(conn: sqlite3.Connection, as_of: Any,
                  actor: str = "scheduler") -> dict[str, Any]:
    """模拟每日调度：把 notify_date <= as_of 的待发通知置为已发送。"""
    as_of_s = _iso(as_of)
    rows = conn.execute(
        "SELECT id FROM notifications WHERE status='pending' AND notify_date <= ? "
        "ORDER BY notify_date, id",
        (as_of_s,),
    ).fetchall()
    ids = [r["id"] for r in rows]
    if ids:
        conn.executemany(
            "UPDATE notifications SET status='sent', "
            "sent_at=datetime('now','localtime') WHERE id=?",
            [(i,) for i in ids],
        )
        audit(conn, "dispatch_notifications", True, actor, "notifications", "",
              f"as_of={as_of_s} 发送 {len(ids)} 条")
        conn.commit()
    pending = conn.execute(
        "SELECT COUNT(*) AS c FROM notifications WHERE status='pending'").fetchone()["c"]
    sent = conn.execute(
        "SELECT COUNT(*) AS c FROM notifications WHERE status='sent'").fetchone()["c"]
    return {"as_of": as_of_s, "sent_now": len(ids), "sent_total": sent,
            "pending_total": pending, "notification_ids": ids}


def overview_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    def count(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]
    return {
        "beekeepers": count("SELECT COUNT(*) FROM beekeepers"),
        "sites": count("SELECT COUNT(*) FROM sites"),
        "provinces": count("SELECT COUNT(DISTINCT province) FROM sites"),
        "reservations": count("SELECT COUNT(*) FROM reservations"),
        "reservations_pending": count("SELECT COUNT(*) FROM reservations WHERE status='pending'"),
        "spray_plans": count("SELECT COUNT(*) FROM spray_plans"),
        "notifications": count("SELECT COUNT(*) FROM notifications"),
        "notifications_pending": count("SELECT COUNT(*) FROM notifications WHERE status='pending'"),
        "notifications_sent": count("SELECT COUNT(*) FROM notifications WHERE status='sent'"),
        "notifications_by_kind": {
            r["kind"]: r["c"] for r in conn.execute(
                "SELECT kind, COUNT(*) AS c FROM notifications GROUP BY kind")
        },
    }
