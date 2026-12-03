#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""放蜂场地预约 · 一季南→北演练脚本。

用法：
    python drill.py                 # 跑 2027 季、260 户合成蜂农，重建专用 SQLite 库
    python drill.py --year 2026 --beekeepers 120 --seed 42
    python drill.py --db data/my.db --keep-db

演练内容（全部通过 FastAPI TestClient 调用真实接口，落 SQLite）：
  1. 协会登记 18 块跨 12 省的场地（蜜源/花期/面积核定箱数上限）；
  2. 260 户蜂农批量预约南→北行程（约 900 笔），系统做间距+容量校验并自动分配点位；
  3. 故意构造 3 类违规下单（意蜂/中蜂间距不足、同蜂种间距不足、超容量）验证拦截，
     并演示整改后成功落单；
  4. 按模拟时间线登记 32 条农户/植保站打药计划，每周调度发送避让通知；
  5. 协会 3 次调整花期（罗平提前、汉中推迟、承德提前），受影响预约逐户重新确认；
  6. 终端打印每块场地占用花名册与每户蜂农的通知清单，并写出报告与 CSV。

产物：
    output/drill_report_<year>.txt   完整终端报告（与屏幕输出一致）
    output/occupancy_<year>.csv      场地占用明细
    output/notifications_<year>.csv 逐户通知
    output/spray_impact_<year>.csv  打药-场地-蜂场命中明细
    data/season_drill_<year>.db      演练 SQLite 库（可用 sqlite 工具/接口继续查）
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import warnings
from datetime import date, timedelta
from pathlib import Path

warnings.filterwarnings("ignore")  # 屏蔽 TestClient/httpx 的版本弃用提示，保持演练输出整洁

# 确保从项目根导入 app 包
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# Windows 终端/重定向统一 UTF-8，避免中文与制表符乱码
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="放蜂场地预约一季演练")
    p.add_argument("--year", type=int, default=2027, help="演练季节年份（默认 2027）")
    p.add_argument("--beekeepers", type=int, default=260, help="合成蜂农户数（默认 260）")
    p.add_argument("--seed", type=int, default=20270214, help="随机种子（固定则可复现）")
    p.add_argument("--db", type=str, default="", help="SQLite 库路径（默认 data/season_drill_<year>.db）")
    p.add_argument("--keep-db", action="store_true", help="保留已有库（默认删除重建）")
    p.add_argument("--out-dir", type=str, default="", help="报告输出目录（默认 output/）")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    year = args.year

    db_path = Path(args.db) if args.db else ROOT / "data" / f"season_drill_{year}.db"
    out_dir = Path(args.out_dir) if args.out_dir else ROOT / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    os.environ["BEE_DB_PATH"] = str(db_path)
    os.environ["BEE_OUTPUT_DIR"] = str(out_dir)

    # 延迟导入：确保环境变量先于 app.config 生效
    from fastapi.testclient import TestClient

    from app import report, services
    from app.database import connect, reset_db_file
    from app.geo import offset_point
    from app.main import app
    from app.seed import build_season_plan, plan_summary

    transcript: list[str] = []

    def emit(text: str = "") -> None:
        print(text)
        transcript.append(text)

    def call(client: TestClient, method: str, path: str, payload: dict | None = None):
        resp = client.request(method, path, json=payload)
        try:
            body = resp.json()
        except Exception:
            body = {"raw": resp.text}
        return resp.status_code, body

    def api_ok(client: TestClient, method: str, path: str, payload: dict | None = None,
               what: str = "") -> tuple[bool, dict]:
        status, body = call(client, method, path, payload)
        if status >= 300:
            emit(f"  [接口失败] {method} {path} {what} -> HTTP {status} "
                 f"{body.get('error', body)}")
            return False, body
        return True, body

    emit("=" * 104)
    emit(f"  放蜂场地预约服务 · {year} 季南→北追花演练（蜂农协会演练脚本）")
    emit("=" * 104)
    emit(f"数据库：{db_path}")
    emit(f"报告目录：{out_dir}")

    # ------------------------------------------------------------------
    # 0) 生成合成一季数据并重建演练库
    # ------------------------------------------------------------------
    emit("\n[0] 生成合成数据（固定种子 %s，%d 户蜂农）..." % (args.seed, args.beekeepers))
    plan = build_season_plan(year=year, n_beekeepers=args.beekeepers, seed=args.seed)
    meta = plan_summary(plan)
    emit(f"    场地 {meta['sites']} 块，覆盖 {len(meta['provinces'])} 个省级区域："
         f"{'、'.join(meta['provinces'])}")
    emit(f"    蜂农 {meta['beekeepers']} 户（意蜂 {meta['yi']} / 中蜂 {meta['zhong']}），"
         f"行程预约规格 {meta['reservations']} 笔，打药计划 {meta['spray_plans']} 条，"
         f"花期变更 {meta['flower_changes']} 次")
    emit("    各场地按行程峰值反推的核定上限（箱）："
         + "；".join(f"{sid}={cap}" for sid, cap in meta["capacity_by_site"].items()))

    if not args.keep_db:
        reset_db_file(db_path)

    demo_records: list[dict] = []
    reconfirm_log: list[dict] = []
    change_results: list[dict] = []
    seed_ok = seed_fail = 0
    drill_rng = random.Random(args.seed + 777)

    with TestClient(app) as client:
        # ----------------------------------------------------------------
        # 1) 协会登记场地
        # ----------------------------------------------------------------
        emit("\n[1] 协会登记各地放蜂场地（POST /api/v1/sites）...")
        site_responses: dict[str, dict] = {}
        for s in plan.sites:
            payload = {k: v for k, v in s.items() if not k.startswith("_")}
            ok, body = api_ok(client, "POST", "/api/v1/sites", payload, f"场地 {s['id']}")
            if not ok:
                return 1
            site_responses[s["id"]] = body
        emit(f"    已登记 {len(site_responses)} 块场地，容量系数与核定上限由服务端按面积计算。")

        # ----------------------------------------------------------------
        # 2) 蜂农名册 + 批量预约
        # ----------------------------------------------------------------
        emit("\n[2] 登记蜂农并按南→北行程批量预约（POST /api/v1/beekeepers、/reservations）...")
        for bk in plan.beekeepers:
            payload = {k: v for k, v in bk.items() if not k.startswith("_")}
            ok, _ = api_ok(client, "POST", "/api/v1/beekeepers", payload, f"蜂农 {bk['id']}")
            if not ok:
                return 1

        for idx, spec in enumerate(plan.reservations, 1):
            ok, body = api_ok(client, "POST", "/api/v1/reservations", spec,
                              f"预约 {spec['beekeeper_id']}->{spec['site_id']}")
            if ok:
                seed_ok += 1
            else:
                seed_fail += 1
                if seed_fail <= 5:
                    err = body.get("error", body)
                    emit(f"    主行程预约被拦：{spec} -> {err.get('code')} {err.get('message')}")
            if idx % 200 == 0:
                emit(f"    已提交 {idx}/{len(plan.reservations)} 笔预约...")
        emit(f"    主行程预约完成：成功 {seed_ok} 笔，失败 {seed_fail} 笔。"
             f"（成功预约均由系统自动分配满足间距的摆放点）")

        # ----------------------------------------------------------------
        # 3) 规则拦截演练（三类违规 + 整改）
        # ----------------------------------------------------------------
        emit("\n[3] 规则校验拦截演练：故意构造违规下单，验证间距/容量硬约束...")

        def get_reservations(site_id: str) -> list[dict]:
            _, body = call(client, "GET", f"/api/v1/reservations?site_id={site_id}&limit=2000")
            return body.get("items", [])

        def add_demo_beekeeper(bid: str, name: str, btype: str, hives: int,
                               province: str, county: str) -> None:
            api_ok(client, "POST", "/api/v1/beekeepers", {
                "id": bid, "name": name, "phone": f"139{90000000 + int(bid[-3:])}",
                "province": province, "county": county,
                "bee_type": btype, "hive_count": hives,
            }, f"演练蜂农 {bid}")

        # 3a) 意蜂 vs 中蜂间距不足（规定 5km，故意只隔 ~1.8km）
        st04 = get_reservations("ST04")
        target_cross = next(r for r in st04 if r["bee_type"] == "yi" and r.get("lat"))
        add_demo_beekeeper("BK901", "周守山（演练户）", "zhong", 45, "陕西", "洋县")
        cx, cy = offset_point(target_cross["lat"], target_cross["lng"], 1.8, 42)
        cross_payload = {
            "beekeeper_id": "BK901", "site_id": "ST04",
            "entry_date": target_cross["entry_date"], "exit_date": target_cross["exit_date"],
            "hives": 40, "lat": round(cx, 6), "lng": round(cy, 6),
            "note": "演练：与意蜂场仅距约1.8km",
        }
        status, body = call(client, "POST", "/api/v1/reservations", cross_payload)
        err = body.get("error", {})
        demos_record = {
            "title": "意蜂蜂场与中蜂蜂场间距不足（规定 ≥ 5 km，实测约 1.8 km）",
            "request": f"BK901 中蜂 40 箱预约 ST04，摆放点 ({cx:.4f},{cy:.4f})，"
                       f"与 {target_cross['beekeeper_name']} 的 {target_cross['id']} 意蜂场同期",
            "http_status": status, "code": err.get("code"),
            "message": err.get("message", ""),
        }
        emit(f"    3a 跨蜂种间距：HTTP {status} {err.get('code')} —— {err.get('message')}")
        # 整改：不指定坐标，由系统自动分配合规点位
        ok, recovery = api_ok(client, "POST", "/api/v1/reservations", {
            "beekeeper_id": "BK901", "site_id": "ST04",
            "entry_date": target_cross["entry_date"], "exit_date": target_cross["exit_date"],
            "hives": 40, "note": "演练整改：改用系统自动分配点位",
        }, "BK901 整改预约")
        if ok:
            p = recovery.get("placement", {})
            demos_record["recovery"] = (
                f"整改成功：系统自动分配点位 {p.get('spot_label')} "
                f"({p.get('lat')},{p.get('lng')})，满足意蜂↔中蜂 ≥5km 要求，"
                f"预约号 {recovery['id']}")
            emit(f"    3a 整改：{demos_record['recovery']}")
        demo_records.append(demos_record)

        # 3b) 同蜂种间距不足（规定 2km，故意只隔 ~1.0km）
        st07 = get_reservations("ST07")
        target_same = next(r for r in st07 if r["bee_type"] == "yi" and r.get("lat"))
        add_demo_beekeeper("BK902", "陈继业（演练户）", "yi", 120, "山东", "莒南县")
        sx, sy = offset_point(target_same["lat"], target_same["lng"], 1.0, 130)
        same_payload = {
            "beekeeper_id": "BK902", "site_id": "ST07",
            "entry_date": target_same["entry_date"], "exit_date": target_same["exit_date"],
            "hives": 120, "lat": round(sx, 6), "lng": round(sy, 6),
            "note": "演练：与同意蜂场仅距约1km",
        }
        status, body = call(client, "POST", "/api/v1/reservations", same_payload)
        err = body.get("error", {})
        demos_record = {
            "title": "同蜂种（意蜂）两个蜂场间距不足（规定 ≥ 2 km，实测约 1.0 km）",
            "request": f"BK902 意蜂 120 箱预约 ST07，摆放点 ({sx:.4f},{sy:.4f})，"
                       f"与 {target_same['beekeeper_name']} 的 {target_same['id']} 意蜂场同期",
            "http_status": status, "code": err.get("code"),
            "message": err.get("message", ""),
        }
        emit(f"    3b 同蜂种间距：HTTP {status} {err.get('code')} —— {err.get('message')}")
        ok, recovery = api_ok(client, "POST", "/api/v1/reservations", {
            "beekeeper_id": "BK902", "site_id": "ST07",
            "entry_date": target_same["entry_date"], "exit_date": target_same["exit_date"],
            "hives": 120, "note": "演练整改：改用系统自动分配点位",
        }, "BK902 整改预约")
        if ok:
            p = recovery.get("placement", {})
            demos_record["recovery"] = (
                f"整改成功：系统自动分配点位 {p.get('spot_label')} "
                f"({p.get('lat')},{p.get('lng')})，满足同蜂种 ≥2km 要求，预约号 {recovery['id']}")
            emit(f"    3b 整改：{demos_record['recovery']}")
        demo_records.append(demos_record)

        # 3c) 超容量：选核定上限最小的场地，单笔投放 = 上限箱数（叠加在场蜂群必然超限）
        small = min(site_responses.values(), key=lambda s: s["capacity_hives"])
        cap = int(small["capacity_hives"])
        fs = date.fromisoformat(small["flower_start"])
        fe = date.fromisoformat(small["flower_end"])
        add_demo_beekeeper("BK903", "李满仓（演练户）", "yi", min(cap, 2000),
                           small["province"], small.get("county") or "")
        cap_payload = {
            "beekeeper_id": "BK903", "site_id": small["id"],
            "entry_date": (fs + timedelta(days=3)).isoformat(),
            "exit_date": (fe - timedelta(days=3)).isoformat(),
            "hives": cap, "note": "演练：单笔即申报满核定上限",
        }
        status, body = call(client, "POST", "/api/v1/reservations", cap_payload)
        err = body.get("error", {})
        cap_details = err.get("details", {})
        demos_record = {
            "title": f"场地总箱数超过蜜源面积核定上限（{small['id']}《{small['name']}》上限 {cap} 箱）",
            "request": f"BK903 单笔申报 {cap} 箱，日期 {cap_payload['entry_date']}~{cap_payload['exit_date']}"
                       f"（花期中段，已有多户蜂场在场）",
            "http_status": status, "code": err.get("code"),
            "message": err.get("message", ""),
        }
        emit(f"    3c 容量上限：HTTP {status} {err.get('code')} —— {err.get('message')}")
        if cap_details:
            emit(f"        校验明细：加入前峰值 {cap_details.get('peak_before')}，"
                 f"加入后峰值 {cap_details.get('peak_after')}，上限 {cap_details.get('capacity_hives')}")
        # 整改：少量箱数 + 花期刚开的清淡时段
        ok, recovery = api_ok(client, "POST", "/api/v1/reservations", {
            "beekeeper_id": "BK903", "site_id": small["id"],
            "entry_date": fs.isoformat(), "exit_date": (fs + timedelta(days=6)).isoformat(),
            "hives": 20, "note": "演练整改：20箱、花期初期短停留",
        }, "BK903 整改预约")
        if ok:
            cc = recovery.get("capacity_check", {})
            demos_record["recovery"] = (
                f"整改成功：20 箱在花期初期 {fs}~{fs + timedelta(days=6)} 进场，"
                f"加入后峰值 {cc.get('peak_after')} ≤ 上限 {cap}，预约号 {recovery['id']}")
            emit(f"    3c 整改：{demos_record['recovery']}")
        demo_records.append(demos_record)

        # ----------------------------------------------------------------
        # 4) 模拟时间线：打药登记 + 每周调度 + 花期变更与重新确认
        # ----------------------------------------------------------------
        emit("\n[4] 进入季节时间线（2027-02-01 ~ 2027-09-10）："
             "登记打药计划、每周调度送达、花期变更逐户重确认...")

        events: list[tuple[str, int, str, dict]] = []
        for p in plan.spray_plans:
            events.append((p["registered_at"], 10, "spray", p))
        for ch in plan.flower_changes:
            events.append((ch["announce_date"], 20, "flower", ch))
        tick = date(year, 2, 1)
        while tick <= date(year, 9, 7):
            events.append((tick.isoformat(), 30, "tick", {"as_of": tick.isoformat()}))
            tick += timedelta(days=7)
        events.sort(key=lambda e: (e[0], e[1]))

        for ev_date, _seq, kind, payload in events:
            if kind == "spray":
                status, body = call(client, "POST", "/api/v1/spray-plans", payload)
                if status >= 300:
                    emit(f"    [{ev_date}] 打药计划 {payload['id']} 登记失败：{body.get('error')}")
                    continue
                emit(f"    [{ev_date}] 登记打药 {body['plan']['id']} "
                     f"{body['plan']['reporter_name']}｜{body['plan']['crop']}·"
                     f"{body['plan']['pesticide']}（{body['plan']['spray_date']} 施药）"
                     f"→ 命中场地 {body['matched_site_count']} 块、"
                     f"蜂农 {body['affected_beekeeper_count']} 户、"
                     f"生成通知 {body['notification_count']} 条"
                     f"（动作：{'转场' if body['action'] == 'relocate' else '关蜂门'}）")
            elif kind == "flower":
                status, body = call(
                    client, "PATCH",
                    f"/api/v1/sites/{payload['site_id']}/flower-window", payload)
                if status >= 300:
                    emit(f"    [{ev_date}] 花期变更 {payload['site_id']} 失败：{body.get('error')}")
                    continue
                change_results.append(body)
                emit(f"    [{ev_date}] 【花期变更】{body['site_id']}："
                     f"{body['old_window']['flower_start']}~{body['old_window']['flower_end']} "
                     f"→ {body['new_window']['flower_start']}~{body['new_window']['flower_end']}；"
                     f"受影响预约 {body['affected_count']} 笔，已发重新确认通知")
                # 当日调度先把花期通知送达
                call(client, "POST", "/api/v1/notifications/dispatch", {"as_of": ev_date})
                # 演练蜂农响应：约 35% 跟随新花期调整日期，其余确认原行程
                pending = get_reservations(payload["site_id"])
                pending = [r for r in pending if r["status"] == "pending"]
                # 调整方式：随花期整体平移同样天数（保持蜂农行程与花期的相对位置）
                new_fs = date.fromisoformat(body["new_window"]["flower_start"])
                new_fe = date.fromisoformat(body["new_window"]["flower_end"])
                old_fs = date.fromisoformat(body["old_window"]["flower_start"])
                delta = (new_fs - old_fs).days
                for r in pending:
                    r_entry = date.fromisoformat(r["entry_date"])
                    r_exit = date.fromisoformat(r["exit_date"])
                    do_adjust = drill_rng.random() < 0.35
                    if do_adjust:
                        ne = r_entry + timedelta(days=delta)
                        nx = r_exit + timedelta(days=delta)
                        if nx > new_fe + timedelta(days=5):
                            nx = new_fe + timedelta(days=5)
                        if ne < new_fs - timedelta(days=5):
                            ne = new_fs - timedelta(days=5)
                        rq = {"action": "adjust",
                              "entry_date": ne.isoformat(), "exit_date": nx.isoformat(),
                              "event_date": ev_date}
                        action_label = "随花期平移调整"
                        new_dates = f"{ne.isoformat()}~{nx.isoformat()}"
                    else:
                        rq = {"action": "confirm", "event_date": ev_date}
                        action_label = "确认原行程"
                        new_dates = f"{r['entry_date']}~{r['exit_date']}"
                    st, rb = call(client, "POST",
                                  f"/api/v1/reservations/{r['id']}/reconfirm", rq)
                    if st >= 300 and do_adjust:
                        # 调整后若触发规则（极小概率），回退为确认原行程
                        st, rb = call(client, "POST",
                                      f"/api/v1/reservations/{r['id']}/reconfirm",
                                      {"action": "confirm", "event_date": ev_date})
                        action_label = "调整被规则拦截，改为确认原行程"
                        new_dates = f"{r['entry_date']}~{r['exit_date']}"
                    reconfirm_log.append({
                        "reservation_id": r["id"],
                        "beekeeper_name": r["beekeeper_name"],
                        "action_label": action_label,
                        "new_dates": new_dates,
                        "status": "ok" if st < 300 else "fail",
                    })
                    mark = "✓" if st < 300 else "✗"
                    emit(f"        {mark} {r['id']} {r['beekeeper_name']}：{action_label} {new_dates}")
                # 回执等通知随当日调度发出
                st, db = call(client, "POST", "/api/v1/notifications/dispatch",
                              {"as_of": ev_date})
                emit(f"        当日调度送达 {db.get('sent_now', 0)} 条通知")
            else:  # tick
                status, body = call(client, "POST", "/api/v1/notifications/dispatch",
                                   {"as_of": payload["as_of"]})
                if body.get("sent_now"):
                    emit(f"    [{ev_date}] 每周调度：送达避让/花期通知 {body['sent_now']} 条"
                         f"（累计已发 {body['sent_total']}，待发 {body['pending_total']}）")

        # 季末兜底调度，确保所有通知送达
        final_date = date(year, 9, 10).isoformat()
        _, final_dispatch = call(client, "POST", "/api/v1/notifications/dispatch",
                                  {"as_of": final_date})
        emit(f"\n[5] 季末调度（{final_date}）：再送达 {final_dispatch.get('sent_now', 0)} 条；"
             f"全季累计已发 {final_dispatch.get('sent_total')} 条，"
             f"待发 {final_dispatch.get('pending_total')} 条")

        # 接口侧总览核对
        _, stats_api = call(client, "GET", "/api/v1/stats")
        emit(f"    接口统计：蜂农 {stats_api['beekeepers']} 户 / 场地 {stats_api['sites']} 块 / "
             f"预约 {stats_api['reservations']} 笔（待重确认 {stats_api['reservations_pending']}）/ "
             f"打药计划 {stats_api['spray_plans']} 条 / 通知 {stats_api['notifications']} 条"
             f"（待发 {stats_api['notifications_pending']}）")

    # ------------------------------------------------------------------
    # 6) 直连演练库生成完整报告 + CSV
    # ------------------------------------------------------------------
    emit("\n[6] 生成终端报告与 CSV 导出...")
    conn = connect(db_path)
    try:
        stats = services.overview_stats(conn)
        overview = report.render_overview(stats, meta)
        demos_text = report.render_rule_demos(demo_records)
        occupancy_text = report.render_occupancy(conn)
        spray_text = report.render_spray_review(conn)
        flower_text = report.render_flower_review(change_results, reconfirm_log)
        roster_text = report.render_notification_roster(conn)
        csv_paths = report.export_csvs(conn, out_dir, year)
    finally:
        conn.close()

    full_report = "\n".join([
        overview, demos_text, occupancy_text, spray_text, flower_text, roster_text,
        f"\n{report.line()}\nCSV 明细已导出：",
        *[f"  - {p}" for p in csv_paths],
        f"\n演练结束：主行程成功 {seed_ok}/{len(plan.reservations)}，"
        f"规则拦截演练 {len(demo_records)} 组全部按预期返回 409，"
        f"花期重确认 {len(reconfirm_log)} 笔，"
        f"季末待发通知 {stats['notifications_pending']} 条、待重确认预约 "
        f"{stats['reservations_pending']} 笔。",
    ])
    emit(full_report)

    report_path = out_dir / f"drill_report_{year}.txt"
    # transcript 末尾已包含 emit(full_report) 的完整报告，直接落盘即为完整演练记录
    report_path.write_text("\n".join(transcript) + "\n", encoding="utf-8")
    emit(f"\n完整报告已保存：{report_path}")
    emit(f"CSV：{', '.join(csv_paths)}")
    emit("演练完成。可用以下命令启动服务自行查接口：")
    emit(f"  set BEE_DB_PATH={db_path} && python -m uvicorn app.main:app --port 8000")

    # 关键不变量自检
    problems = []
    if seed_fail:
        problems.append(f"主行程 {seed_fail} 笔失败")
    if stats["notifications_pending"] != 0:
        problems.append(f"仍有 {stats['notifications_pending']} 条通知未送达")
    if stats["reservations_pending"] != 0:
        problems.append(f"仍有 {stats['reservations_pending']} 笔预约待重新确认")
    if any(d["http_status"] != 409 for d in demo_records):
        problems.append("存在规则演练未按预期被 409 拦截")
    if problems:
        emit("\n[自检] 发现问题：" + "；".join(problems))
        return 2
    emit("\n[自检] 全部通过：主行程全部落单、三类违规均被拦截、通知全部送达、花期预约全部重确认。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
