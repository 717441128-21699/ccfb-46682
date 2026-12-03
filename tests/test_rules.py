"""业务规则与服务层测试（python -m unittest discover -s tests 或 pytest）。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import rules, services
from app.database import init_db
from app.seed import build_season_plan


class RuleTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        # 一块位于 (30.0, 114.0) 的油菜场地，面积 1000 亩、系数 0.3 -> 上限 300 箱
        self.site = services.create_site(self.conn, {
            "id": "ST01", "name": "测试油菜场", "province": "湖北", "county": "测试县",
            "lat": 30.0, "lng": 114.0, "nectar_type": "rape",
            "area_mu": 1000.0, "hives_per_mu": 0.30,
            "flower_start": date(2027, 3, 1), "flower_end": date(2027, 3, 31),
        })
        self.bk_yi = services.create_beekeeper(self.conn, {
            "id": "BK001", "name": "意蜂户甲", "province": "湖北",
            "bee_type": "yi", "hive_count": 100})
        self.bk_zhong = services.create_beekeeper(self.conn, {
            "id": "BK002", "name": "中蜂户乙", "province": "湖北",
            "bee_type": "zhong", "hive_count": 40})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _booking(self, bid="BK001", sid="ST01", entry="2027-03-05", exit_="2027-03-20",
                 hives=100, lat=None, lng=None):
        return services.create_reservation(self.conn, {
            "beekeeper_id": bid, "site_id": sid,
            "entry_date": entry, "exit_date": exit_, "hives": hives,
            "lat": lat, "lng": lng})


class TestGeo(RuleTestBase):
    def test_haversine_one_degree_latitude(self):
        d = rules.haversine_km(30.0, 114.0, 31.0, 114.0)
        self.assertAlmostEqual(d, 111.32, delta=0.5)

    def test_offset_roundtrip_distance(self):
        from app.geo import offset_point
        lat, lng = offset_point(30.0, 114.0, 5.0, 90)  # 正东
        self.assertAlmostEqual(rules.haversine_km(30.0, 114.0, lat, lng), 5.0, delta=0.05)


class TestSpacingRules(RuleTestBase):
    def test_same_type_too_close_rejected(self):
        r1 = self._booking(lat=30.0, lng=114.0)  # 第一户占中心
        with self.assertRaises(rules.RuleViolationError) as cm:
            self._booking(bid="BK001", lat=30.009, lng=114.0)  # 北约 1.0km，同意蜂
        self.assertEqual(cm.exception.code, "SPACING_TOO_CLOSE")
        self.assertIn("2 公里", cm.exception.message)

    def test_cross_type_requires_5km(self):
        self._booking(bid="BK001", lat=30.0, lng=114.0)
        # 中蜂放在约 3km 处 -> 跨蜂种要求 5km，拒绝
        with self.assertRaises(rules.RuleViolationError) as cm:
            self._booking(bid="BK002", hives=40, lat=30.027, lng=114.0)
        self.assertEqual(cm.exception.code, "SPACING_TOO_CLOSE")
        self.assertIn("5 公里", cm.exception.message)
        # 放到约 6km 外 -> 通过
        r2 = self._booking(bid="BK002", hives=40, lat=30.054, lng=114.0)
        self.assertIsNotNone(r2["id"])

    def test_non_overlapping_dates_may_share_spot(self):
        self._booking(entry="2027-03-01", exit_="2027-03-10", lat=30.0, lng=114.0)
        # 日期不重叠（3/20 才进场），同一坐标应允许
        r2 = self._booking(bid="BK002", hives=40, entry="2027-03-20", exit_="2027-03-30",
                           lat=30.0, lng=114.0)
        self.assertEqual(r2["lat"], 30.0)

    def test_auto_spot_assignment_unique_and_compliant(self):
        r1 = self._booking()  # 不传坐标 -> 自动点位
        self.assertTrue(r1["spot_label"])
        r2 = self._booking(bid="BK002", hives=40)  # 中蜂，自动找 ≥5km 点位
        self.assertTrue(r2["spot_label"])
        d = rules.haversine_km(r1["lat"], r1["lng"], r2["lat"], r2["lng"])
        self.assertGreaterEqual(d, 5.0 - 1e-6)


class TestCapacityRules(RuleTestBase):
    def test_capacity_exceeded_rejected(self):
        # 上限 300 箱；单笔 300 + 已有 100 必然超
        self._booking(hives=100)
        with self.assertRaises(rules.RuleViolationError) as cm:
            self._booking(bid="BK001", hives=300, entry="2027-03-10", exit_="2027-03-25")
        self.assertEqual(cm.exception.code, "CAPACITY_EXCEEDED")
        self.assertGreater(cm.exception.details["peak_after"], 300)

    def test_peak_counts_overlapping_intervals(self):
        peak = rules.peak_concurrent_hives([
            (date(2027, 3, 1), date(2027, 3, 10), 100),
            (date(2027, 3, 5), date(2027, 3, 15), 200),
            (date(2027, 3, 12), date(2027, 3, 20), 50),
        ])
        # 3/5~3/10 同时 100+200=300；3/12~3/15 为 200+50=250
        self.assertEqual(peak, 300)


class TestSprayAndNotifications(RuleTestBase):
    def _spray(self, **over):
        payload = {
            "id": "SP01", "reporter_kind": "plant_protection",
            "reporter_name": "测试县植保站", "province": "湖北", "county": "测试县",
            "crop": "油菜", "pesticide": "噻虫嗪", "toxicity": "high",
            "spray_date": "2027-03-15", "efficacy_days": 12, "radius_km": 5.0,
            "lat": 30.05, "lng": 114.02,  # 距场地中心约 5.7km? 调整为近处
        }
        payload.update(over)
        return services.create_spray_plan(self.conn, payload)

    def test_spray_matches_and_creates_relocate_notice(self):
        self._booking(entry="2027-03-10", exit_="2027-03-25")
        # 打药点距中心约 5.6km（30.05 纬度 -> 5.56km），半径给 8 确保命中
        result = self._spray(radius_km=8.0)
        self.assertEqual(result["matched_site_count"], 1)
        self.assertEqual(result["affected_beekeeper_count"], 1)
        self.assertEqual(result["action"], "relocate")  # 高毒 + 持效12天
        notes = services.list_notifications(self.conn, beekeeper_id="BK001")
        self.assertEqual(len(notes), 1)
        n = notes[0]
        self.assertEqual(n["kind"], "spray_avoid")
        self.assertEqual(n["action"], "relocate")
        # 通知窗口：打药前一天 3/14 ~ 打药+药效 3/27；notify_date=窗口起
        self.assertEqual(n["window_start"], "2027-03-14")
        self.assertEqual(n["window_end"], "2027-03-27")
        self.assertEqual(n["notify_date"], "2027-03-14")
        self.assertEqual(n["status"], "pending")
        # 调度：3/13 还不到发送日；3/14 起发送
        early = services.dispatch_due(self.conn, date(2027, 3, 13))
        self.assertEqual(early["sent_now"], 0)
        due = services.dispatch_due(self.conn, date(2027, 3, 14))
        self.assertEqual(due["sent_now"], 1)
        again = services.dispatch_due(self.conn, date(2027, 3, 20))
        self.assertEqual(again["sent_now"], 0)  # 幂等

    def test_far_spray_matches_nothing(self):
        self._booking()
        result = self._spray(id="SP02", lat=31.5, lng=115.0, radius_km=4.0)
        self.assertEqual(result["matched_site_count"], 0)
        self.assertEqual(result["notification_count"], 0)

    def test_low_toxic_short_efficacy_means_close_hive(self):
        self._booking()
        result = self._spray(id="SP03", pesticide="戊唑醇", toxicity="low",
                             efficacy_days=3, spray_date="2027-03-15", radius_km=8.0)
        self.assertEqual(result["action"], "close_hive")


class TestFlowerChangeAndReconfirm(RuleTestBase):
    def test_flower_shift_flags_and_reconfirm_flow(self):
        # 一笔紧贴旧花期尾部的预约：3/20~4/05（旧花期 3/1~3/31，重叠到 3/31）
        r = self._booking(entry="2027-03-20", exit_="2027-04-05", hives=80)
        result = services.update_flower_window(self.conn, "ST01", {
            "flower_start": date(2027, 3, 10), "flower_end": date(2027, 4, 10),
            "reason": "倒春寒推迟", "announce_date": date(2027, 3, 8)})
        self.assertGreaterEqual(result["affected_count"], 1)
        row = services.get_reservation(self.conn, r["id"])
        self.assertEqual(row["status"], "pending")
        # 蜂农确认原行程
        rc = services.reconfirm_reservation(self.conn, r["id"], action="confirm",
                                            event_date=date(2027, 3, 8))
        self.assertEqual(rc["reservation"]["status"], "reconfirmed")
        notes = services.list_notifications(self.conn, beekeeper_id="BK001")
        kinds = {n["kind"] for n in notes}
        self.assertIn("flower_change", kinds)
        self.assertIn("receipt", kinds)
        # 回执通知日期取模拟操作日
        receipt = [n for n in notes if n["kind"] == "receipt"][0]
        self.assertEqual(receipt["notify_date"], "2027-03-08")


class TestSeedPlanLoadsClean(unittest.TestCase):
    """合成计划经真实服务层灌库时，所有主行程都必须通过规则校验。"""

    def test_small_season_plan_all_bookings_accepted(self):
        plan = build_season_plan(n_beekeepers=60, seed=20270214)
        self.assertGreaterEqual(len(plan.sites), 18)
        self.assertGreaterEqual(len({s["province"] for s in plan.sites}), 10)
        tmp = tempfile.TemporaryDirectory()
        try:
            conn = init_db(Path(tmp.name) / "seed.db")
            for s in plan.sites:
                services.create_site(conn, {k: v for k, v in s.items() if not k.startswith("_")})
            for b in plan.beekeepers:
                services.create_beekeeper(conn, {k: v for k, v in b.items() if not k.startswith("_")})
            failures = []
            for spec in plan.reservations:
                try:
                    services.create_reservation(conn, dict(spec))
                except Exception as e:  # noqa: BLE001
                    failures.append((spec, getattr(e, "code", str(e))))
            self.assertEqual(failures, [], msg=f"存在未通过规则的行程：{failures[:5]}")
            stats = services.overview_stats(conn)
            self.assertEqual(stats["reservations"], len(plan.reservations))
            conn.close()
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
