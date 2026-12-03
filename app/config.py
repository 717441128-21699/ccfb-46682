"""全局配置与全省统一的业务规则参数。

数据库/输出目录均可通过环境变量覆盖，便于演练脚本使用独立的临时库：
- BEE_DB_PATH    SQLite 数据库文件路径
- BEE_DATA_DIR   数据目录（默认 <项目根>/data）
- BEE_OUTPUT_DIR 报告输出目录（默认 <项目根>/output）
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.environ.get("BEE_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.environ.get("BEE_DB_PATH", str(DATA_DIR / "bee_reserve.db")))
OUTPUT_DIR = Path(os.environ.get("BEE_OUTPUT_DIR", str(BASE_DIR / "output")))

# ---------------------------------------------------------------------------
# 全省统一规定（演练数据与接口校验都以这里为准；接口 GET /api/v1/rules 会回显）
# ---------------------------------------------------------------------------
RULES: dict[str, float | int | str] = {
    # 1) 两个蜂场（蜂农的摆放点）之间的最小间距，单位公里
    "min_distance_same_type_km": 2.0,
    # 意蜂与中蜂蜂场之间间距要求更大（意蜂盗性强，易引发盗蜂打斗）
    "min_distance_cross_type_km": 5.0,
    # 2) 场地按蜜源面积核定箱数上限时，不同蜜源的每亩承载系数（箱/亩）
    "hives_per_mu": {
        "rape": 0.30,      # 油菜
        "locust": 0.22,    # 洋槐（刺槐）
        "vitex": 0.16,     # 荆条
        "linden": 0.25,    # 椴树
    },
    # 3) 打药通报：打药前 1 天起进入避让通知窗口，至打药日 + 药效期天数结束
    "spray_notice_lead_days": 1,
    # 高毒农药或持效期达到该天数的打药计划，建议直接转场，其余建议关蜂门
    "relocate_toxicity": "high",
    "relocate_efficacy_days_min": 10,
    # 花期调整后，预约与新花期重叠天数低于停留天数该比例，或重叠量变化达到该天数，即判为受影响
    "flower_overlap_ratio_threshold": 0.6,
    "flower_overlap_shift_days": 2,
    # 自动分配摆放点时的网格步长与最大半径
    "spot_grid_step_km": 0.8,
    "spot_search_radius_km": 10.0,
}

NECTAR_LABELS = {
    "rape": "油菜",
    "locust": "洋槐(刺槐)",
    "vitex": "荆条",
    "linden": "椴树",
}

BEE_TYPE_LABELS = {"yi": "意蜂", "zhong": "中蜂"}
STATUS_LABELS = {
    "confirmed": "已确认",
    "pending": "待重新确认",
    "reconfirmed": "已重新确认",
    "cancelled": "已取消",
}
