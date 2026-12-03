# 放蜂场地预约与蜂业调度服务 · 接口文档

> 面向省蜂农协会的跨区域转地放蜂后台：场地登记、蜂农行程预约、蜂场间距与箱数上限校验、
> 花期变更与预约重新确认、农户/植保站打药计划登记、避让通知生成与调度、占用与通知报表。
>
- 技术栈：Python 3.10+ / FastAPI / Pydantic v2 / SQLite（标准库 `sqlite3`）
- 代码入口：`app/main.py`；业务规则：`app/rules.py`；服务层：`app/services.py`
- 交互文档（启动服务后可直接试调用）：Swagger `http://127.0.0.1:8000/docs`，ReDoc `/redoc`，OpenAPI `/openapi.json`

---

## 1. 快速开始

```bash
# 1) 安装依赖（当前验证环境已预装；版本见 requirements.txt）
pip install -r requirements.txt

# 2) 启动服务（SQLite 库默认 data/bee_reserve.db，首次启动自动建表）
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# 3) 跑一季南→北演练（自动造数、走完整接口链路、打印报告并导出 CSV）
python drill.py
# 可选：python drill.py --year 2027 --beekeepers 260 --seed 20270214

# 4) 运行测试
python -m pytest tests/ -q
```

环境变量：

| 变量 | 作用 | 默认 |
|---|---|---|
| `BEE_DB_PATH` | SQLite 数据库文件路径 | `data/bee_reserve.db` |
| `BEE_DATA_DIR` | 数据目录 | `<项目根>/data` |
| `BEE_OUTPUT_DIR` | 报告/CSV 输出目录 | `<项目根>/output` |

演练脚本默认使用独立库 `data/season_drill_<year>.db`，每次删除重建，保证可复现。

---

## 2. 全局约定

- 所有业务接口前缀：`/api/v1`；请求/响应均为 `application/json`。
- 日期统一 `YYYY-MM-DD`（ISO 8601）；时间戳由 SQLite `datetime('now','localtime')` 生成。
- 编号：蜂农 `BK001…`、场地 `ST01…`、预约 `RS000001…`、打药计划 `SP01…`、通知 `NT000001…`；
  也可在创建时显式传入编号（重复编号返回 `409 DUPLICATE_ID`）。
- 枚举：
  - 蜂种 `bee_type`：`yi`=意蜂（西方蜜蜂）、`zhong`=中蜂（中华蜜蜂）
  - 蜜源 `nectar_type`：`rape`=油菜、`locust`=洋槐(刺槐)、`vitex`=荆条、`linden`=椴树
  - 农药毒性 `toxicity`：`low` / `medium` / `high`
  - 预约状态 `status`：`confirmed`=已确认、`pending`=待重新确认、`reconfirmed`=已重新确认、`cancelled`=已取消
  - 通知类型 `kind`：`flower_change`=花期变更、`spray_avoid`=打药避让、`receipt`=确认回执、`system`
  - 通知动作 `action`：`reconfirm`=重新确认、`close_hive`=关蜂门、`relocate`=转场避让、`info`
  - 通知状态：`pending`=待发送、`sent`=已送达、`read`

### 错误响应

业务规则冲突与资源不存在使用统一结构：

```json
{ "error": { "code": "SPACING_TOO_CLOSE", "message": "蜂场间距不足：…", "details": { } } }
```

| HTTP | code | 含义 |
|---|---|---|
| 404 | `NOT_FOUND` | 蜂农/场地/预约/打药计划不存在 |
| 409 | `SPACING_TOO_CLOSE` | 蜂场间距小于规定值（`details.conflicts` 为全部冲突明细） |
| 409 | `CAPACITY_EXCEEDED` | 加入后同期在放箱数峰值超过场地核定上限 |
| 409 | `NO_COMPLIANT_SPOT` | 场地摆点范围内找不到满足间距的自动点位 |
| 409 | `DUPLICATE_ID` | 显式编号已存在 |
| 409 | `INVALID_DATE_RANGE` | 日期区间非法 |
| 422 | FastAPI 校验错误 | 请求字段缺失/类型或取值不合法（Pydantic 标准格式） |

---

## 3. 业务规则（服务端强制，`GET /api/v1/rules` 实时回显）

### 3.1 蜂场间距（R1）

两个蜂场（一笔预约的实际摆放点坐标）在**行程时间重叠**期间，距离不得小于：

| 蜂场组合 | 最小间距 |
|---|---|
| 意蜂 ↔ 意蜂、中蜂 ↔ 中蜂（同蜂种） | **2.0 km** |
| 意蜂 ↔ 中蜂（跨蜂种，要求更大） | **5.0 km** |

- 距离用 Haversine 大圆公式计算；校验是**全局**的：不同场地的蜂场只要时间重叠且坐标过近同样拦截。
- 创建预约时若传 `lat/lng`，按指定坐标校验；不传坐标则由系统在场地周边网格
  （步长 0.8 km、半径取场地 `spot_radius_km`）中，按“距场地中心由近到远”贪心寻找
  第一个满足全部间距约束的点位，返回 `spot_label` 与坐标。
- 修改预约（`PATCH`）与花期改期（reconfirm `adjust`）都会用新日期/坐标**重新跑**容量与间距校验。

### 3.2 场地箱数上限（R2）

- 每块场地登记蜜源面积 `area_mu`（亩）与每亩核定承载系数 `hives_per_mu`，
  服务端计算 `capacity_hives = floor(area_mu × hives_per_mu)`。默认系数：
  油菜 0.30、洋槐 0.22、荆条 0.16、椴树 0.25（箱/亩）。
- 容量按**时间轴事件扫描求同日在放箱数峰值**：进场日 +hives、出场次日 −hives（进出日均含）。
  新预约加入后的峰值 `peak_after` 必须 ≤ `capacity_hives`，否则 `CAPACITY_EXCEEDED`。
  这样先到的短停留蜂场不会被后到的长停留蜂场“重复相加”。

### 3.3 打药避让通知（R3）

- 登记打药计划时，以打药点为圆心、`radius_km` 为通报半径，与各**场地中心**距离 ≤ 半径即命中该场地。
- 防护窗口：`window_start = 打药日 − 1 天`（打药前一天），`window_end = 打药日 + efficacy_days`（药效期结束）。
- 该场地内所有状态有效、且停留区间与防护窗口相交的预约，其蜂农各生成一条 `spray_avoid` 通知，
  `notify_date = window_start`，由调度接口按模拟/实际日期置为 `sent`。
- 动作建议：农药毒性 `high` 或持效期 ≥ 10 天 → `relocate`（转场避让）；其余 → `close_hive`
  （打药清晨关巢门、傍晚开窗、药效期限飞补饲）。
- 距所有场地都超过半径的打药计划（如远处农田）命中 0 块场地、不发通知。
- 通知按 `dedup_key = spray:{计划id}:{预约id}` 幂等，重复登记/扫描不会重复生成。

### 3.4 花期变更与重新确认（R4）

- 协会 `PATCH /sites/{id}/flower-window` 发布新花期后，系统比较每笔在效预约与旧/新花期的重叠天数，
  满足其一即判为受影响：
  1. 与新花期重叠天数 < 停留天数 × 0.6；
  2. 与旧、新花期重叠天数之差的绝对值 ≥ 2 天。
- 受影响预约置 `pending`，逐户生成 `flower_change` 通知（`action=reconfirm`）。
- 蜂农调用 `POST /reservations/{id}/reconfirm`：
  - `action=confirm`：维持原行程，状态 → `reconfirmed`，生成回执；
  - `action=adjust`：提交新进出日期，服务端重跑容量/间距校验后改期，状态 → `reconfirmed`，生成回执；
    若新日期触发规则则返回 409，演练脚本会回退为确认原行程。

### 3.5 通知调度

`POST /api/v1/notifications/dispatch {"as_of": "YYYY-MM-DD"}` 把所有
`status=pending 且 notify_date ≤ as_of` 的通知置为 `sent`。生产环境由定时任务每日调用
（例如每天早上发送当天到期的避让提醒）；演练脚本按周推进模拟时钟调用。

---

## 4. 接口详情

### 4.1 基础

#### `GET /`
服务自描述。响应：
```json
{"service":"放蜂场地预约与蜂业调度服务","version":"1.0.0",
 "docs":"/docs","api_prefix":"/api/v1","health":"/health"}
```

#### `GET /health`
```json
{"status":"ok","db":"D:\\...\\data\\bee_reserve.db","sites_registered":18}
```

#### `GET /api/v1/rules`
回显全部规则参数与枚举文案（见 3 节），前端/演练可据此展示“规定公里数”等。

#### `GET /api/v1/stats`
全库计数：`beekeepers / sites / provinces / reservations / reservations_pending /
spray_plans / notifications / notifications_pending / notifications_sent /
notifications_by_kind`。

---

### 4.2 蜂农

#### `POST /api/v1/beekeepers`
登记一户蜂农（协会建档）。

请求示例：
```json
{
  "id": "BK001",
  "name": "王建国",
  "phone": "13800001234",
  "province": "河南",
  "county": "驻马店",
  "bee_type": "yi",
  "hive_count": 120
}
```
| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 否 | 不传自动生成 `BKxxx` |
| `name` | 是 | 1–50 字 |
| `phone` | 否 | 手机号（通知渠道留档） |
| `province` / `county` | province 必填 | 所属协会/家乡行政区 |
| `bee_type` | 是 | `yi` / `zhong` |
| `hive_count` | 是 | 自家箱数，1–5000 |

响应 `201`：蜂农记录（含 `created_at`）。

#### `GET /api/v1/beekeepers`
查询参数：`province`、`bee_type`、`q`（姓名/编号/电话模糊）、`limit`（默认 500，≤2000）、`offset`。
响应：`{"total":260,"limit":500,"offset":0,"items":[…]}`。

#### `GET /api/v1/beekeepers/{beekeeper_id}`
蜂农详情，额外返回 `reservations`（其全部行程）与 `notifications`（其全部通知）。

---

### 4.3 放蜂场地

#### `POST /api/v1/sites`
协会登记一块场地。请求示例：
```json
{
  "id": "ST01",
  "name": "罗平金鸡峰丛油菜场",
  "province": "云南",
  "city": "曲靖",
  "county": "罗平县",
  "lat": 24.883,
  "lng": 104.312,
  "nectar_type": "rape",
  "area_mu": 7820,
  "hives_per_mu": 0.30,
  "spot_radius_km": 15,
  "buffer_km": 5,
  "flower_start": "2027-02-15",
  "flower_end": "2027-03-25",
  "season_year": 2027,
  "remark": "滇东油菜核心区"
}
```
- `hives_per_mu` 省略时按 `nectar_type` 取全省默认系数；
- 响应 `201` 为场地记录，含服务端计算的 `capacity_hives`（本例 2346）。

#### `GET /api/v1/sites`
查询参数 `province`、`nectar_type`；按花期开始日排序，返回 `{"total":n,"items":[…]}`。

#### `GET /api/v1/sites/{site_id}`
场地详情 + `current_occupancy`（`peak_hives / capacity_hives / utilization / reservation_count`）
+ `reservations`（该场地全部有效蜂场，含坐标、点位、状态）。

#### `PATCH /api/v1/sites/{site_id}/flower-window`
协会发布花期调整（天气提前/推迟）。请求：
```json
{
  "flower_start": "2027-02-05",
  "flower_end": "2027-03-15",
  "reason": "入冬气温偏高，罗平油菜花期提前约10天",
  "announce_date": "2027-02-18"
}
```
响应（节选）：
```json
{
  "site_id": "ST01", "site_name": "罗平金鸡峰丛油菜场",
  "old_window": {"flower_start": "2027-02-15", "flower_end": "2027-03-25"},
  "new_window": {"flower_start": "2027-02-05", "flower_end": "2027-03-15"},
  "reason": "…", "announce_date": "2027-02-18",
  "affected_count": 11,
  "affected": [{"reservation_id":"RS000522","beekeeper_id":"BK152","beekeeper_name":"江轩昌",
               "entry_date":"2027-02-13","exit_date":"2027-02-28","hives":180,
               "reason":"花期移动后与旧/新花期重叠范围变化 7 天"}],
  "notification_ids": ["NT000123", "…"]
}
```
副作用：场地花期更新；受影响预约置 `pending`；生成花期变更通知（幂等键含新花期与预约号）。

---

### 4.4 预约（蜂农行程）

#### `POST /api/v1/reservations`
蜂农按行程预约场地与进出场日期。请求：
```json
{
  "beekeeper_id": "BK001",
  "site_id": "ST01",
  "entry_date": "2027-02-20",
  "exit_date": "2027-03-22",
  "hives": 120,
  "lat": 24.8974,
  "lng": 104.2645,
  "note": "自带标记箱"
}
```
- `hives` 省略时取蜂农登记箱数；
- `lat/lng` 必须同时给或同时省略；省略则自动分配合规点位；
- 服务端依次执行：蜂农/场地存在性 → 日期合法性 → **容量峰值校验** → **间距校验/自动选点** → 落库。

成功响应 `201`（在预约联表字段之外附加）：
```json
{
  "id": "RS000001", "beekeeper_id": "BK001", "site_id": "ST01",
  "entry_date": "2027-02-20", "exit_date": "2027-03-22", "hives": 120,
  "bee_type": "yi", "lat": 24.8974, "lng": 104.2645, "spot_label": "P619",
  "status": "confirmed", "beekeeper_name": "王建国", "site_name": "罗平金鸡峰丛油菜场",
  "capacity_check": {"capacity_hives": 2346, "peak_before": 1800, "peak_after": 1920, "utilization": 0.8186},
  "placement": {"lat": 24.8974, "lng": 104.2645, "spot_label": "P619", "distance_from_center_km": 4.8}
}
```

间距违规响应 `409`：
```json
{ "error": { "code": "SPACING_TOO_CLOSE",
  "message": "蜂场间距不足：该摆放点与「韩玉达」的意蜂蜂场（洋县朱鹮之乡油菜场，点位 P479）相距 0.47 公里，意蜂与中蜂之间规定间距不得小于 5 公里",
  "details": { "conflicts": [ { "reservation_id":"RS000572", "beekeeper_name":"魏远凤",
      "other_bee_type":"yi", "distance_km":0.47, "required_km":5.0,
      "entry_date":"2027-03-13", "exit_date":"2027-04-03" } ] } } }
```

#### `GET /api/v1/reservations`
查询参数 `site_id`、`beekeeper_id`、`status`、`limit`（默认 2000）。返回 `{"total":n,"items":[联表预约…]}`。

#### `GET /api/v1/reservations/{reservation_id}`
单笔预约详情（含蜂农姓名/电话/省份、场地名称/省份/蜜源）。

#### `PATCH /api/v1/reservations/{reservation_id}`
修改日期/箱数/坐标/备注（字段全部可选）。修改后重新校验容量与间距（排除自身），成功后状态回到 `confirmed` 并返回更新结果与校验信息。

#### `POST /api/v1/reservations/{reservation_id}/reconfirm`
花期变更后的重新确认。请求：
```json
// 维持原行程
{ "action": "confirm", "event_date": "2027-03-10" }
// 跟随新花期调整
{ "action": "adjust", "entry_date": "2027-03-23", "exit_date": "2027-04-10", "event_date": "2027-03-10" }
```
`adjust` 必须给新日期；服务端重跑全部规则，通过后状态为 `reconfirmed`，并生成一张 `receipt` 回执通知。
响应：`{"reservation":{…状态 reconfirmed…},"action":"confirm","receipt_notification_id":"NT000900"}`。

---

### 4.5 打药计划

#### `POST /api/v1/spray-plans`
农户或植保站登记打药计划，登记即完成场地匹配与通知生成。请求示例：
```json
{
  "id": "SP02",
  "reporter_kind": "plant_protection",
  "reporter_name": "罗平县植保植检站",
  "phone": "0871-xxxxxxx",
  "province": "云南", "county": "罗平县",
  "crop": "冬小麦",
  "pesticide": "噻虫嗪",
  "toxicity": "high",
  "spray_date": "2027-03-20",
  "efficacy_days": 12,
  "radius_km": 5.0,
  "lat": 24.89, "lng": 104.30,
  "registered_at": "2027-03-08",
  "note": "统防统治"
}
```
响应 `201` 关键内容：
```json
{
  "plan": { "id":"SP02", … },
  "action": "relocate",
  "protection_window": {"start": "2027-03-19", "end": "2027-04-01"},
  "matched_site_count": 1,
  "affected_beekeeper_count": 2,
  "notification_count": 2,
  "notification_ids": ["NT000301","NT000302"],
  "matched_sites": [
    { "site_id":"ST01", "site_name":"罗平金鸡峰丛油菜场", "province":"云南",
      "distance_to_site_km": 2.1,
      "window_start":"2027-03-19", "window_end":"2027-04-01",
      "affected_count": 2,
      "nearest_spot": {"reservation_id":"RS000123","beekeeper_name":"…","distance_km":0.8},
      "affected_reservations": [ {"reservation_id":"RS000123","beekeeper_id":"BK0xx",
        "beekeeper_name":"…","hives":120,"entry_date":"…","exit_date":"…"} ] }
  ]
}
```

#### `GET /api/v1/spray-plans`
按打药日期排序的全部计划：`{"total":32,"items":[…]}`。

#### `GET /api/v1/spray-plans/{plan_id}`
计划详情 + `matches`（命中场地及受影响预约完整行）+ `action` 判定。

---

### 4.6 通知与调度

#### `GET /api/v1/notifications`
查询参数 `beekeeper_id`、`kind`、`status`、`limit`（默认 5000）。每条含蜂农姓名/电话/蜂种/省份、场地名、
标题、正文（含完整避让指引）、动作、窗口、`notify_date`、`status`、`sent_at`。

#### `POST /api/v1/notifications/dispatch`
调度扫描（生产由定时任务每日调用）：
```json
{ "as_of": "2027-03-08" }
```
响应：
```json
{"as_of":"2027-03-08","sent_now":8,"sent_total":12,"pending_total":2,"notification_ids":["NT000009",…]}
```

---

### 4.7 报表与审计

#### `GET /api/v1/reports/occupancy`
每块场地的占用汇总与全部蜂场花名册：
```json
{ "items": [ { "site": {…场地…}, "reservations": […],
               "peak_hives": 1922, "capacity_hives": 2346,
               "utilization": 0.819, "booked_hive_sum": 2102 } ] }
```

#### `GET /api/v1/reports/notifications`
`{"beekeepers":[…全部蜂农…], "notifications_by_beekeeper": {"BK001":[…通知…]}}`，
演练终端“逐户通知清单”即由此数据渲染。

#### `GET /api/v1/audit-logs?limit=200`
关键操作留痕（建场地/建蜂农/预约成功/规则拦截之外的成功变更/花期调整/打药登记/调度发送），
返回 `{"total":n,"items":[{"id","created_at","actor","action","target_type","target_id","ok","detail"}]}`。
规则校验失败时服务层直接抛 409（不落预约），演练脚本会记录全部违规尝试与响应。

---

## 5. 演练脚本 `drill.py`

脚本通过 **FastAPI TestClient 调用全部真实接口**（不直接写业务表），在约 25 秒内跑完一整季：

1. **造数**（固定随机种子，可复现）：18 块场地跨 12 个省级区域
   （云南→四川→陕西→河南→山东→河北→辽宁→北京→山西→内蒙古→吉林→黑龙江），
   蜜源沿 油菜→洋槐→荆条→椴树 推进；260 户蜂农（187 意蜂 / 73 中蜂）、923 笔南→北行程；
   32 条打药计划（26 条命中、6 条远离场地）；3 次花期变更（罗平提前 10 天、汉中推迟 7 天、承德提前 4 天）。
   场地面积按“行程时间轴峰值 ×1.22 ÷ 系数”反推，保证核定上限天然容纳主行程。
2. **登记与预约**：逐户建档、逐笔下单，服务端完成容量/间距校验并自动分配点位。
3. **规则拦截演练**：故意构造 3 组违规下单并展示 `409` 明细，随后整改成功：
   - 中蜂摆放点距意蜂场约 0.5–1.8 km（要求 ≥5 km）；
   - 同意蜂两个蜂场相距约 1 km（要求 ≥2 km）；
   - 单笔申报等于最小场地核定上限（叠加在场蜂群导致超容量）。
4. **时间线模拟**：按日期排序处理打药登记、花期变更（含 98 笔受影响预约的逐户确认/改期）、
   每周调度发送通知；终端实时打印每个事件。
5. **报告输出**：
   - 终端完整打印：总览 → 规则拦截记录 → **每块场地占用花名册**（每个蜂场的编号/蜂农/蜂种/箱数/日期/点位坐标/状态、峰值与上限、占用条）
     → 打药命中复核（每条计划命中场地、距离、窗口、涉及蜂农）→ 花期变更与重确认明细
     → **每户蜂农的通知清单**（263 户逐户列示，无通知户也标注）；
   - 写入 `output/drill_report_<year>.txt`（完整记录）；
   - 导出 `output/occupancy_<year>.csv`、`output/notifications_<year>.csv`、`output/spray_impact_<year>.csv`（UTF-8 BOM，Excel 可直接打开）；
   - 演练库 `data/season_drill_<year>.db` 可继续用 sqlite 或启动服务（设 `BEE_DB_PATH`）查看。
6. **自检**：主行程 0 失败、3 组违规均返回 409、季末待发通知与待确认预约均为 0，否则退出码非 0。

常用参数：

```bash
python drill.py --year 2026 --beekeepers 120 --seed 42
python drill.py --db data/my_drill.db --keep-db
```

终端输出样例（节选自 `output/console_final.txt`）：

```
[3] 规则校验拦截演练：...
    3a 跨蜂种间距：HTTP 409 SPACING_TOO_CLOSE —— ...相距 0.47 公里，意蜂与中蜂之间规定间距不得小于 5 公里
    3a 整改：整改成功：系统自动分配点位 P449 (33.201441,107.622316) ... 预约号 RS000904
    3c 容量上限：HTTP 409 CAPACITY_EXCEEDED —— 场地「饶河完达山椴树场」...上限为 710 箱...峰值达 ...
[2027-03-10] 【花期变更】ST04：... → ...；受影响预约 58 笔，已发重新确认通知
...
【ST05】浉河董家河油菜场
   核定上限：10713 箱   实测峰值： ... 箱   占用率： 81.x%  ██████████░░
     RS000... BK...  王...  意蜂  120箱  03-27→04-16  点位 P... (..., ...) [已确认]
BK901  周守山（演练户） 中蜂 45箱 陕西·洋县  通知 3 条（已送达 3）
   ├ 2027-03-10 [花期变更·重新确认] ST04 【花期变更·请重新确认】...
   └ 2027-03-23 [打药避让·转场避让] SP06 【打药避让·转场】...2027-03-24 打药 [sent]
```

---

## 6. 生产化建议

- 用多 worker 部署：`python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2`
  （SQLite 建议配合定期备份；更高并发可将 `app/services.py` 的 SQL 平移到 PostgreSQL，接口层无需改动）。
- 定时任务：每日清晨调用 `POST /api/v1/notifications/dispatch`（`as_of=当天`）发送到期通知；
  花期变更由协会管理端调用 `PATCH .../flower-window` 触发。
- 通知渠道：当前落库即“短信+APP推送”记录，可在 `dispatch_due` 成功发送处接入短信网关/推送（保持幂等）。
- 距离参数、容量系数、窗口天数集中在 `app/config.py` 的 `RULES`，协会调整规定后改一处即可，
  `GET /api/v1/rules` 与文档同步更新。
- 所有写操作写入 `audit_log`，便于协会复盘与责任追溯。

## 7. 目录结构

```
workspace/
├── app/
│   ├── main.py        # FastAPI 路由、异常处理、启动建表
│   ├── config.py      # 路径与全省统一规则参数
│   ├── database.py    # SQLite 连接与 schema
│   ├── schemas.py     # Pydantic 请求模型
│   ├── geo.py         # Haversine 距离/坐标偏移/终端宽度
│   ├── rules.py       # 间距/峰值容量/自动点位/打药匹配/花期影响
│   ├── services.py    # 业务用例与 SQL 编排
│   ├── seed.py        # 多省数百户一季合成数据（固定种子）
│   └── report.py      # 终端报告与 CSV 导出
├── tests/
│   ├── test_rules.py  # 规则与服务层测试（含 60 户全量灌库）
│   └── test_api.py    # TestClient HTTP 全链路测试
├── docs/API.md        # 本文件
├── drill.py           # 一季演练脚本
├── requirements.txt
├── pytest.ini
└── README.md
```
