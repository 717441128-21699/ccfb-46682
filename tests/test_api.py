"""FastAPI HTTP 层测试：通过 TestClient + 依赖覆盖使用临时库。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import init_db
from app.main import app, get_conn


class TestApiFlow(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "api.db"
        schema_conn = init_db(self.db_path)
        schema_conn.close()
        # 测试串行发请求，使用一条跨线程共享连接（check_same_thread=False），
        # 并在 tearDown 中先关闭再删临时目录，避免 Windows 文件占用
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")

        def override_conn():
            yield self.conn

        app.dependency_overrides[get_conn] = override_conn
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.conn.close()
        self.tmp.cleanup()

    def test_health_and_rules(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")
        r = self.client.get("/api/v1/rules")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["rules"]["min_distance_cross_type_km"], 5.0)

    def test_full_reservation_and_notification_flow(self):
        # 登记蜂农
        r = self.client.post("/api/v1/beekeepers", json={
            "id": "BK001", "name": "测试蜂农", "province": "陕西",
            "bee_type": "yi", "hive_count": 120})
        self.assertEqual(r.status_code, 201, r.text)
        # 登记场地（1000 亩 * 0.3 = 300 箱上限）
        r = self.client.post("/api/v1/sites", json={
            "id": "ST01", "name": "测试场地", "province": "陕西", "county": "测试县",
            "lat": 33.0, "lng": 107.0, "nectar_type": "rape",
            "area_mu": 1000.0, "flower_start": "2027-03-15", "flower_end": "2027-04-15"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["capacity_hives"], 300)
        # 预约（自动分配点位）
        r = self.client.post("/api/v1/reservations", json={
            "beekeeper_id": "BK001", "site_id": "ST01",
            "entry_date": "2027-03-20", "exit_date": "2027-04-05", "hives": 120})
        self.assertEqual(r.status_code, 201, r.text)
        rid = r.json()["id"]
        self.assertTrue(r.json()["placement"]["spot_label"])
        # 超容量预约 -> 409
        r = self.client.post("/api/v1/reservations", json={
            "beekeeper_id": "BK001", "site_id": "ST01",
            "entry_date": "2027-03-25", "exit_date": "2027-04-10", "hives": 300})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["error"]["code"], "CAPACITY_EXCEEDED")
        # 登记打药计划（近场地、高毒长持效 -> 转场通知）
        r = self.client.post("/api/v1/spray-plans", json={
            "id": "SP01", "reporter_kind": "plant_protection",
            "reporter_name": "测试植保站", "crop": "油菜", "pesticide": "噻虫嗪",
            "toxicity": "high", "spray_date": "2027-03-28", "efficacy_days": 12,
            "radius_km": 8.0, "lat": 33.05, "lng": 107.02})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(r.json()["matched_site_count"], 1)
        self.assertEqual(r.json()["notification_count"], 1)
        # 调度：打药前一天为 2027-03-27（notify_date=窗口起），前一天尚未到期
        r = self.client.post("/api/v1/notifications/dispatch", json={"as_of": "2027-03-26"})
        self.assertEqual(r.json()["sent_now"], 0)
        r = self.client.post("/api/v1/notifications/dispatch", json={"as_of": "2027-03-27"})
        self.assertGreaterEqual(r.json()["sent_now"], 1)
        # 花期变更 -> 预约待确认
        r = self.client.patch("/api/v1/sites/ST01/flower-window", json={
            "flower_start": "2027-03-22", "flower_end": "2027-04-22",
            "reason": "倒春寒推迟", "announce_date": "2027-03-10"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreaterEqual(r.json()["affected_count"], 1)
        r = self.client.get("/api/v1/reservations?site_id=ST01&status=pending")
        pending = r.json()["items"]
        self.assertTrue(pending)
        # 蜂农重新确认
        rid = pending[0]["id"]
        r = self.client.post(f"/api/v1/reservations/{rid}/reconfirm",
                             json={"action": "confirm", "event_date": "2027-03-10"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["reservation"]["status"], "reconfirmed")
        # 报表接口
        r = self.client.get("/api/v1/reports/occupancy")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()["items"]), 1)
        r = self.client.get("/api/v1/reports/notifications")
        self.assertEqual(r.status_code, 200)
        self.assertIn("BK001", r.json()["notifications_by_beekeeper"])
        # 404
        r = self.client.get("/api/v1/sites/NOPE")
        self.assertEqual(r.status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
