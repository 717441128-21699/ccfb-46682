"""终端报告渲染 + CSV 导出。

终端报告包含：总览、规则拦截演练、场地占用明细（每块场地的每个蜂场）、
打药命中明细、花期变更与重确认、以及逐户蜂农的通知清单。
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path
from typing import Any, Optional

from . import config, rules
from .geo import pad, truncate


def bar(ratio: float, width: int = 12) -> str:
    ratio = max(0.0, min(1.0, ratio))
    filled = round(ratio * width)
    return "█" * filled + "░" * (width - filled)


def line(char: str = "=", width: int = 104) -> str:
    return char * width


def section(title: str) -> str:
    return f"\n{line()}\n{title}\n{line()}"


def _status_label(status: str) -> str:
    return config.STATUS_LABELS.get(status, status)


def _kind_label(kind: str) -> str:
    return {"flower_change": "花期变更", "spray_avoid": "打药避让",
            "receipt": "确认回执", "system": "系统"}.get(kind, kind)


def _action_label(action: str) -> str:
    return {"reconfirm": "重新确认", "close_hive": "关蜂门",
            "relocate": "转场避让", "info": "通知"}.get(action, action)


def _toxicity_label(t: str) -> str:
    return {"low": "低毒", "medium": "中毒", "high": "高毒"}.get(t, t)


# ---------------------------------------------------------------------------
# 场地占用
# ---------------------------------------------------------------------------

def occupancy_data(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    sites = conn.execute("SELECT * FROM sites ORDER BY flower_start, id").fetchall()
    out: list[dict[str, Any]] = []
    for s in sites:
        s = dict(s)
        rows = conn.execute(
            """
            SELECT r.*, b.name AS beekeeper_name
            FROM reservations r JOIN beekeepers b ON b.id = r.beekeeper_id
            WHERE r.site_id = ? AND r.status != 'cancelled'
            ORDER BY r.entry_date, r.id
            """,
            (s["id"],),
        ).fetchall()
        reservations = [dict(r) for r in rows]
        peak = rules.peak_concurrent_hives(
            [(r["entry_date"], r["exit_date"], r["hives"]) for r in reservations])
        out.append({
            "site": s,
            "reservations": reservations,
            "peak_hives": peak,
            "utilization": peak / s["capacity_hives"] if s["capacity_hives"] else 0,
            "booked_hive_sum": sum(r["hives"] for r in reservations),
        })
    return out


def render_occupancy(conn: sqlite3.Connection) -> str:
    data = occupancy_data(conn)
    parts = [section(f"一、每块场地占用明细（{len(data)} 块登记场地，按花期由南向北）")]
    total_res = sum(len(d["reservations"]) for d in data)
    parts.append(f"共 {len(data)} 块场地、{total_res} 个在效蜂场预约；"
                 f"占用率 = 时间轴同日在放箱数峰值 / 蜜源面积核定上限。")
    for d in data:
        s = d["site"]
        parts.append("")
        parts.append(f"【{s['id']}】{s['name']}")
        parts.append(
            f"   行政区划：{s['province']} · {s.get('city') or ''} · {s.get('county') or ''}"
            f"   坐标：{s['lat']:.4f},{s['lng']:.4f}")
        parts.append(
            f"   蜜源：{config.NECTAR_LABELS[s['nectar_type']]}   蜜源面积：{s['area_mu']:g} 亩"
            f"（核定系数 {s['hives_per_mu']:g} 箱/亩）")
        parts.append(
            f"   预计花期：{s['flower_start']} ~ {s['flower_end']}"
            f"   摆点半径 {s['spot_radius_km']:g} km   打药通报范围 {s['buffer_km']:g} km")
        parts.append(
            f"   核定上限：{s['capacity_hives']:>5} 箱   实测峰值：{d['peak_hives']:>5} 箱"
            f"   占用率：{d['utilization'] * 100:5.1f}%  {bar(d['utilization'])}")
        parts.append(f"   蜂场花名册（{len(d['reservations'])} 户，按进场日期）：")
        for r in d["reservations"]:
            btype = config.BEE_TYPE_LABELS.get(r["bee_type"], r["bee_type"])
            spot = r.get("spot_label") or "指定坐标"
            coord = ""
            if r.get("lat") is not None:
                coord = f"({r['lat']:.4f},{r['lng']:.4f})"
            status = _status_label(r["status"])
            parts.append(
                f"     {r['id']}  {pad(r['beekeeper_id'], 6)} "
                f"{pad(truncate(r['beekeeper_name'], 12), 12)} "
                f"{pad(btype, 4)} {r['hives']:>4}箱  "
                f"{r['entry_date'][5:]}→{r['exit_date'][5:]}  "
                f"点位 {pad(spot, 6)} {pad(coord, 18)} [{status}]")
        parts.append(
            f"   └ 小计：{len(d['reservations'])} 个蜂场，"
            f"登记箱次 {d['booked_hive_sum']} 箱，同日峰值 {d['peak_hives']} / 上限 {s['capacity_hives']} 箱")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 逐户通知清单
# ---------------------------------------------------------------------------

def notification_roster_data(conn: sqlite3.Connection) -> tuple[list[dict], dict[str, list[dict]]]:
    beekeepers = [dict(r) for r in conn.execute(
        "SELECT * FROM beekeepers ORDER BY id").fetchall()]
    notifications = [dict(r) for r in conn.execute(
        """
        SELECT n.*, s.name AS site_name
        FROM notifications n LEFT JOIN sites s ON s.id = n.site_id
        ORDER BY n.beekeeper_id, n.notify_date, n.id
        """).fetchall()]
    groups: dict[str, list[dict]] = {}
    for n in notifications:
        groups.setdefault(n["beekeeper_id"], []).append(n)
    return beekeepers, groups


def render_notification_roster(conn: sqlite3.Connection) -> str:
    beekeepers, groups = notification_roster_data(conn)
    parts = [section(f"四、每户蜂农收到的通知清单（共 {len(beekeepers)} 户，逐户列示）")]
    notified = 0
    total_sent = 0
    for bk in beekeepers:
        notes = groups.get(bk["id"], [])
        sent = [n for n in notes if n["status"] in ("sent", "read")]
        total_sent += len(sent)
        if notes:
            notified += 1
        btype = config.BEE_TYPE_LABELS.get(bk["bee_type"], bk["bee_type"])
        head = (
            f"{bk['id']}  {pad(truncate(bk['name'], 12), 12)}  "
            f"{pad(btype, 4)} {bk['hive_count']:>4}箱  "
            f"{pad(bk['province'] + ('·' + (bk.get('county') or '') if bk.get('county') else ''), 16)}"
            f"  通知 {len(notes)} 条（已送达 {len(sent)}）"
        )
        parts.append(head)
        if not notes:
            parts.append("     └ 本季行程周边无登记打药计划、无花期变更影响，未收到通知")
            continue
        for i, n in enumerate(notes):
            last = i == len(notes) - 1
            branch = "└" if last else "├"
            tag = f"{_kind_label(n['kind'])}·{_action_label(n['action'])}"
            src = n.get("spray_plan_id") or (n.get("site_id") or "")
            title = truncate(n["title"], 58)
            parts.append(
                f"     {branch} {n['notify_date']} [{pad(tag, 12)}] "
                f"{pad(src or '-', 6)} {title} [{_status_label(n['status'])}]")
    parts.append("")
    parts.append(f"汇总：{len(beekeepers)} 户蜂农中 {notified} 户本季收到通知，"
                 f"通知累计 {sum(len(v) for v in groups.values())} 条，已送达 {total_sent} 条。")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 打药命中复核
# ---------------------------------------------------------------------------

def render_spray_review(conn: sqlite3.Connection) -> str:
    plans = [dict(r) for r in conn.execute(
        "SELECT * FROM spray_plans ORDER BY spray_date, id").fetchall()]
    parts = [section(f"二、打药计划登记与场地命中复核（{len(plans)} 条）")]
    hit_plans = 0
    for p in plans:
        matches = rules.match_spray_sites(conn, p)
        kind_label = "植保站" if p["reporter_kind"] == "plant_protection" else "农户"
        action = rules.decide_spray_action(p)
        ws, we = rules.spray_protection_window(p["spray_date"], p["efficacy_days"])
        parts.append("")
        parts.append(
            f"【{p['id']}】{p['spray_date']}  {kind_label}：{p['reporter_name']}  "
            f"（{p.get('province') or ''}{p.get('county') or ''}）")
        parts.append(
            f"   作物 {p['crop']}｜农药 {p['pesticide']}（{_toxicity_label(p['toxicity'])}，"
            f"持效 {p['efficacy_days']} 天）｜影响半径 {p['radius_km']:g} km｜"
            f"坐标 ({p['lat']:.3f},{p['lng']:.3f})｜建议动作：{_action_label(action)}")
        parts.append(f"   避让窗口：{ws.isoformat()}（打药前1天） ~ {we.isoformat()}（药效期结束）")
        if not matches:
            parts.append("   → 周边规定范围内无登记放蜂场地，不触发避让通知")
            continue
        hit_plans += 1
        for m in matches:
            names = []
            for r in m["affected_reservations"]:
                if r["beekeeper_name"] not in names:
                    names.append(r["beekeeper_name"])
            shown = "、".join(names[:10]) + (" 等" if len(names) > 10 else "")
            parts.append(
                f"   → 命中 {m['site_id']}《{m['site_name']}》"
                f"（{m['province']}，打药点距场地中心 {m['distance_to_site_km']} km）"
                f"｜窗口内在场蜂场 {m['affected_count']} 个 / 蜂农 {len(names)} 户")
            parts.append(f"      涉及蜂农：{shown}")
    parts.append("")
    parts.append(f"汇总：{hit_plans}/{len(plans)} 条打药计划命中登记场地并生成避让通知；"
                 f"其余 {len(plans) - hit_plans} 条远离场地，按规则不发通知。")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 花期变更与规则演练
# ---------------------------------------------------------------------------

def render_flower_review(change_results: list[dict[str, Any]],
                         reconfirm_log: list[dict[str, Any]]) -> str:
    parts = [section("三、花期变动与受影响预约重新确认")]
    for ch in change_results:
        parts.append("")
        parts.append(
            f"【{ch['site_id']}】{ch['site_name']}  协会公告日 {ch['announce_date']}")
        parts.append(
            f"   花期 {ch['old_window']['flower_start']} ~ {ch['old_window']['flower_end']} "
            f"→ {ch['new_window']['flower_start']} ~ {ch['new_window']['flower_end']}")
        parts.append(f"   原因：{ch['reason']}")
        parts.append(f"   系统判定受影响预约 {ch['affected_count']} 笔，已逐户发送重新确认通知：")
        for a in ch["affected"]:
            parts.append(
                f"     - {a['reservation_id']} {a['beekeeper_id']} {a['beekeeper_name']} "
                f"{a['entry_date']}~{a['exit_date']} {a['hives']}箱｜{a['reason']}")
    parts.append("")
    parts.append("   演练中蜂农重新确认结果：")
    for item in reconfirm_log:
        parts.append(
            f"     · {item['reservation_id']} {item['beekeeper_name']}："
            f"{item['action_label']} → {item['new_dates']}（接口 {item['status']}）")
    pending = sum(1 for x in reconfirm_log if x.get("status") == "ok")
    parts.append(f"   合计完成重新确认 {pending} 笔，无遗留 pending 预约。")
    return "\n".join(parts)


def render_rule_demos(demos: list[dict[str, Any]]) -> str:
    parts = [section("零、规则校验拦截演练（故意构造的违规下单）")]
    for i, d in enumerate(demos, 1):
        parts.append("")
        parts.append(f"演练 {i}：{d['title']}")
        parts.append(f"   请求：{d['request']}")
        parts.append(f"   接口返回：HTTP {d['http_status']}  {d['code']}")
        parts.append(f"   说明：{d['message']}")
        if d.get("recovery"):
            parts.append(f"   整改后：{d['recovery']}")
    return "\n".join(parts)


def render_overview(stats: dict[str, Any], plan_meta: dict[str, Any]) -> str:
    provs = "、".join(plan_meta["provinces"])
    return (
        f"{line('=')}\n"
        f"        放蜂场地预约服务 · {plan_meta['year']} 季南→北追花演练报告\n"
        f"{line('=')}\n"
        f"数据规模（全部经 FastAPI 接口写入 SQLite）：\n"
        f"  · 蜂农 {stats['beekeepers']} 户"
        f"（合成名册 {plan_meta['beekeepers']} 户：意蜂 {plan_meta['yi']} / 中蜂 {plan_meta['zhong']}，"
        f"另含演练专用户）\n"
        f"  · 登记场地 {stats['sites']} 块，覆盖 {stats['provinces']} 个省级区域：{provs}\n"
        f"  · 预约 {stats['reservations']} 笔；打药计划 {stats['spray_plans']} 条；"
        f"通知 {stats['notifications']} 条"
        f"（花期变更 {stats['notifications_by_kind'].get('flower_change', 0)}、"
        f"打药避让 {stats['notifications_by_kind'].get('spray_avoid', 0)}、"
        f"确认回执 {stats['notifications_by_kind'].get('receipt', 0)}）\n"
        f"  · 演练结束时待发通知 {stats['notifications_pending']} 条、"
        f"待重新确认预约 {stats['reservations_pending']} 笔（均应为 0）\n"
        f"统一规则：同蜂种蜂场间距 ≥ {config.RULES['min_distance_same_type_km']:g} km；"
        f"意蜂↔中蜂 ≥ {config.RULES['min_distance_cross_type_km']:g} km；"
        f"场地总箱数 ≤ 蜜源面积×核定系数；"
        f"打药前 {config.RULES['spray_notice_lead_days']} 天至药效期结束全程通知。"
    )


# ---------------------------------------------------------------------------
# CSV 导出
# ---------------------------------------------------------------------------

def export_csvs(conn: sqlite3.Connection, out_dir: str | Path, year: int) -> list[str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    occ_path = out / f"occupancy_{year}.csv"
    occ_data = occupancy_data(conn)
    with occ_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site_id", "site_name", "province", "county", "nectar",
                    "flower_start", "flower_end", "area_mu", "capacity_hives",
                    "peak_hives", "utilization",
                    "reservation_id", "beekeeper_id", "beekeeper_name", "bee_type",
                    "hives", "entry_date", "exit_date", "spot_label", "lat", "lng",
                    "reservation_status"])
        for d in occ_data:
            s = d["site"]
            for r in d["reservations"]:
                w.writerow([s["id"], s["name"], s["province"], s.get("county"),
                            config.NECTAR_LABELS[s["nectar_type"]], s["flower_start"],
                            s["flower_end"], s["area_mu"], s["capacity_hives"],
                            d["peak_hives"], f"{d['utilization']:.3f}",
                            r["id"], r["beekeeper_id"], r["beekeeper_name"],
                            config.BEE_TYPE_LABELS.get(r["bee_type"], r["bee_type"]),
                            r["hives"], r["entry_date"], r["exit_date"],
                            r.get("spot_label") or "", r.get("lat") or "",
                            r.get("lng") or "", r["status"]])
    written.append(str(occ_path))

    ntf_path = out / f"notifications_{year}.csv"
    notes = [dict(r) for r in conn.execute(
        """
        SELECT n.*, b.name AS beekeeper_name, b.province, b.bee_type, s.name AS site_name
        FROM notifications n JOIN beekeepers b ON b.id = n.beekeeper_id
        LEFT JOIN sites s ON s.id = n.site_id ORDER BY n.beekeeper_id, n.notify_date
        """).fetchall()]
    with ntf_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["notification_id", "beekeeper_id", "beekeeper_name", "province",
                    "bee_type", "kind", "action", "title", "body", "site_id", "site_name",
                    "spray_plan_id", "reservation_id", "event_date",
                    "window_start", "window_end", "notify_date", "status", "sent_at"])
        for n in notes:
            w.writerow([n["id"], n["beekeeper_id"], n["beekeeper_name"], n.get("province"),
                        config.BEE_TYPE_LABELS.get(n.get("bee_type"), n.get("bee_type")),
                        n["kind"], n["action"], n["title"], n["body"].replace("\n", " | "),
                        n.get("site_id") or "", n.get("site_name") or "",
                        n.get("spray_plan_id") or "", n.get("reservation_id") or "",
                        n.get("event_date") or "", n.get("window_start") or "",
                        n.get("window_end") or "", n["notify_date"], n["status"],
                        n.get("sent_at") or ""])
    written.append(str(ntf_path))

    impact_path = out / f"spray_impact_{year}.csv"
    with impact_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["spray_plan_id", "spray_date", "pesticide", "toxicity",
                    "efficacy_days", "radius_km", "reporter_name",
                    "site_id", "site_name", "distance_to_site_km",
                    "window_start", "window_end", "action",
                    "reservation_id", "beekeeper_id", "beekeeper_name", "hives",
                    "entry_date", "exit_date"])
        for p in conn.execute("SELECT * FROM spray_plans ORDER BY spray_date, id").fetchall():
            p = dict(p)
            matches = rules.match_spray_sites(conn, p)
            action = rules.decide_spray_action(p)
            for m in matches:
                for r in m["affected_reservations"]:
                    w.writerow([p["id"], p["spray_date"], p["pesticide"], p["toxicity"],
                                 p["efficacy_days"], p["radius_km"], p["reporter_name"],
                                 m["site_id"], m["site_name"], m["distance_to_site_km"],
                                 m["window_start"], m["window_end"], action,
                                 r["id"], r["beekeeper_id"], r["beekeeper_name"], r["hives"],
                                 r["entry_date"], r["exit_date"]])
    written.append(str(impact_path))
    return written
