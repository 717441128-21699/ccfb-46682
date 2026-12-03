"""SQLite 连接管理与建表脚本。

只用 Python 标准库 sqlite3，零 ORM 依赖；所有业务 SQL 在 services.py。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from . import config

SCHEMA = """
PRAGMA foreign_keys = ON;

-- 蜂农（几百户）
CREATE TABLE IF NOT EXISTS beekeepers (
    id           TEXT PRIMARY KEY,              -- BK001 ...
    name         TEXT NOT NULL,
    phone        TEXT,
    province     TEXT NOT NULL,                -- 所属协会/省份
    county       TEXT,
    bee_type     TEXT NOT NULL CHECK (bee_type IN ('yi','zhong')), -- 意蜂/中蜂
    hive_count   INTEGER NOT NULL CHECK (hive_count > 0),
    created_at   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 协会登记的放蜂场地（跨省追花路线上的各块场地）
CREATE TABLE IF NOT EXISTS sites (
    id               TEXT PRIMARY KEY,         -- ST01 ...
    name             TEXT NOT NULL,
    province         TEXT NOT NULL,
    city             TEXT,
    county           TEXT,
    lat              REAL NOT NULL,
    lng              REAL NOT NULL,
    nectar_type      TEXT NOT NULL CHECK (nectar_type IN ('rape','locust','vitex','linden')),
    area_mu          REAL NOT NULL CHECK (area_mu > 0),      -- 蜜源面积（亩）
    hives_per_mu     REAL NOT NULL CHECK (hives_per_mu > 0),-- 面积核定系数（箱/亩）
    capacity_hives   INTEGER NOT NULL CHECK (capacity_hives > 0), -- 按面积核定的总箱数上限
    spot_radius_km   REAL NOT NULL DEFAULT 10, -- 蜂场摆放点可分配半径
    buffer_km        REAL NOT NULL DEFAULT 5,  -- 场地周边打药通报规定范围
    flower_start     TEXT NOT NULL,           -- 预计花期起 YYYY-MM-DD
    flower_end       TEXT NOT NULL,           -- 预计花期止
    season_year      INTEGER NOT NULL DEFAULT 2027,
    remark           TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 预约（一笔 = 一户蜂农在某场地的一个蜂场行程，含实际摆放点坐标）
CREATE TABLE IF NOT EXISTS reservations (
    id            TEXT PRIMARY KEY,             -- RS000001 ...
    beekeeper_id  TEXT NOT NULL REFERENCES beekeepers(id),
    site_id       TEXT NOT NULL REFERENCES sites(id),
    entry_date    TEXT NOT NULL,               -- 进场日期（含）
    exit_date     TEXT NOT NULL,               -- 出场日期（含）
    hives         INTEGER NOT NULL CHECK (hives > 0),
    bee_type      TEXT NOT NULL CHECK (bee_type IN ('yi','zhong')), -- 下单时蜂种快照
    lat           REAL,                        -- 蜂场摆放点纬度（为空则系统自动分配）
    lng           REAL,
    spot_label    TEXT,                        -- 点位编号
    status        TEXT NOT NULL DEFAULT 'confirmed'
                  CHECK (status IN ('confirmed','pending','reconfirmed','cancelled')),
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_res_site   ON reservations(site_id);
CREATE INDEX IF NOT EXISTS idx_res_keeper  ON reservations(beekeeper_id);
CREATE INDEX IF NOT EXISTS idx_res_status ON reservations(status);
CREATE INDEX IF NOT EXISTS idx_res_dates  ON reservations(entry_date, exit_date);

-- 农户 / 植保站登记的打药计划
CREATE TABLE IF NOT EXISTS spray_plans (
    id              TEXT PRIMARY KEY,         -- SP01 ...
    reporter_kind   TEXT NOT NULL CHECK (reporter_kind IN ('farmer','plant_protection')),
    reporter_name   TEXT NOT NULL,
    phone           TEXT,
    province        TEXT,
    county          TEXT,
    crop            TEXT NOT NULL,             -- 作物
    pesticide       TEXT NOT NULL,             -- 农药名称
    toxicity        TEXT NOT NULL DEFAULT 'medium'
                    CHECK (toxicity IN ('low','medium','high')),
    spray_date      TEXT NOT NULL,             -- 计划打药日期
    efficacy_days   INTEGER NOT NULL CHECK (efficacy_days > 0), -- 药效/持效期（天）
    radius_km       REAL NOT NULL CHECK (radius_km > 0),        -- 通报影响半径
    lat             REAL NOT NULL,
    lng             REAL NOT NULL,
    registered_at   TEXT,                       -- 登记日期（演练模拟时钟用）
    note            TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_spray_date ON spray_plans(spray_date);

-- 通知（花期变更重新确认、打药避让、重确认回执等）
CREATE TABLE IF NOT EXISTS notifications (
    id              TEXT PRIMARY KEY,          -- NT000001 ...
    beekeeper_id    TEXT NOT NULL REFERENCES beekeepers(id),
    reservation_id  TEXT REFERENCES reservations(id),
    site_id         TEXT REFERENCES sites(id),
    spray_plan_id   TEXT REFERENCES spray_plans(id),
    kind            TEXT NOT NULL CHECK (kind IN ('flower_change','spray_avoid','receipt','system')),
    title           TEXT NOT NULL,
    body            TEXT NOT NULL,
    action          TEXT NOT NULL CHECK (action IN ('reconfirm','close_hive','relocate','info')),
    event_date      TEXT,                      -- 业务事件日（花期公告日/打药日）
    window_start    TEXT,                      -- 通知生效窗口起（打药前一天）
    window_end      TEXT,                      -- 通知窗口止（药效期结束）
    notify_date     TEXT NOT NULL,             -- 应送达日期（调度扫描据此发送）
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','sent','read')),
    channel         TEXT NOT NULL DEFAULT '短信+APP推送',
    dedup_key       TEXT UNIQUE,              -- 幂等去重
    created_at      TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    sent_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_ntf_keeper ON notifications(beekeeper_id);
CREATE INDEX IF NOT EXISTS idx_ntf_status ON notifications(status, notify_date);

-- 操作审计（规则拦截、关键变更留痕）
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    actor       TEXT,
    action      TEXT NOT NULL,
    target_type TEXT,
    target_id   TEXT,
    ok          INTEGER NOT NULL,
    detail      TEXT
);
"""


def connect(db_path: Optional[str | Path] = None) -> sqlite3.Connection:
    """打开一个带 Row 工厂、外键约束的 SQLite 连接。"""
    path = Path(db_path) if db_path else config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Optional[str | Path] = None) -> sqlite3.Connection:
    """建表（幂等）并返回连接。"""
    conn = connect(db_path)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def reset_db_file(db_path: Optional[str | Path] = None) -> Path:
    """删除数据库文件（演练每次从零跑一遍）。调用前不得有连接占用。"""
    path = Path(db_path) if db_path else config.DB_PATH
    if path.exists():
        path.unlink()
    # 同时清理可能的 WAL/SHM 旁路文件
    for suffix in ("-wal", "-shm"):
        side = path.with_name(path.name + suffix)
        if side.exists():
            side.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
