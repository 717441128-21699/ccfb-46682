"""一季（默认 2027 年）南→北追花放蜂的合成演练数据。

全部数据由固定随机种子生成，保证演练可复现：
- 18 块协会登记场地，跨云南、四川、陕西、河南、山东、河北、辽宁、北京、
  山西、内蒙古、吉林、黑龙江 12 个省级区域，蜜源依次为油菜→洋槐→荆条→椴树；
- 260 户蜂农（约七成意蜂转地大转场，三成中蜂就近/短线转地）；
- 每户 1~6 段行程，合计约 900 笔预约，日期严格沿花期由南向北推进；
- 32 条打药计划（26 条命中场地、6 条远离场地不命中）；
- 3 次花期调整（罗平提前、汉中推迟、承德提前）。

场地面积不是拍脑袋：先生成全部行程，用规则层的时间轴峰值算法算出每块场地
同期在放箱数峰值，再按「峰值 × 1.22 ÷ 每亩系数」反推蜜源面积，
使 API 落库的核定上限天然容纳全部主行程（留出约 20% 余量给演练追加动作）。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from . import config, rules
from .geo import offset_point

SEED_DEFAULT = 20270214
YEAR_DEFAULT = 2027

# ---------------------------------------------------------------------------
# 场地模板：按花期由南向北排序（坐标为场地中心，数据为演练虚构）
# ---------------------------------------------------------------------------
SITE_TEMPLATES: list[dict[str, Any]] = [
    dict(id="ST01", name="罗平金鸡峰丛油菜场", province="云南", city="曲靖", county="罗平县",
         lat=24.8830, lng=104.3120, nectar_type="rape", coef=0.30,
         fs=(2, 15), fe=(3, 25), remark="滇东油菜核心区，春繁第一站"),
    dict(id="ST02", name="广汉三星堆平原油菜场", province="四川", city="德阳", county="广汉市",
         lat=30.9960, lng=104.2850, nectar_type="rape", coef=0.30,
         fs=(3, 5), fe=(4, 5), remark="成都平原油菜带"),
    dict(id="ST03", name="安州雎水油菜场", province="四川", city="绵阳", county="安州区",
         lat=31.5370, lng=104.4140, nectar_type="rape", coef=0.30,
         fs=(3, 10), fe=(4, 10), remark="川西北丘陵油菜"),
    dict(id="ST04", name="洋县朱鹮之乡油菜场", province="陕西", city="汉中", county="洋县",
         lat=33.2230, lng=107.5450, nectar_type="rape", coef=0.30,
         fs=(3, 15), fe=(4, 15), remark="汉中盆地油菜花海"),
    dict(id="ST05", name="浉河董家河油菜场", province="河南", city="信阳", county="浉河区",
         lat=32.1260, lng=114.0720, nectar_type="rape", coef=0.30,
         fs=(3, 22), fe=(4, 18), remark="豫南油菜带"),
    dict(id="ST06", name="确山留庄油菜场", province="河南", city="驻马店", county="确山县",
         lat=32.8050, lng=114.0250, nectar_type="rape", coef=0.30,
         fs=(3, 25), fe=(4, 20), remark="淮北平原油菜"),
    dict(id="ST07", name="莒南马鬐山洋槐场", province="山东", city="临沂", county="莒南县",
         lat=35.1730, lng=118.8350, nectar_type="locust", coef=0.22,
         fs=(4, 20), fe=(5, 15), remark="鲁南刺槐林，洋槐蜜主产地"),
    dict(id="ST08", name="卢氏熊耳山洋槐场", province="河南", city="三门峡", county="卢氏县",
         lat=34.0580, lng=111.0550, nectar_type="locust", coef=0.20,
         fs=(4, 25), fe=(5, 20), remark="豫西山区刺槐"),
    dict(id="ST09", name="临城崆山洋槐场", province="河北", city="邢台", county="临城县",
         lat=37.4430, lng=114.5030, nectar_type="locust", coef=0.20,
         fs=(5, 5), fe=(5, 25), remark="太行山南段刺槐"),
    dict(id="ST10", name="普兰店皮口洋槐场", province="辽宁", city="大连", county="普兰店区",
         lat=39.3950, lng=121.9650, nectar_type="locust", coef=0.22,
         fs=(5, 15), fe=(6, 5), remark="辽东半岛刺槐花期晚于关内"),
    dict(id="ST11", name="赞皇嶂石岩荆条场", province="河北", city="石家庄", county="赞皇县",
         lat=37.6560, lng=114.3830, nectar_type="vitex", coef=0.16,
         fs=(6, 5), fe=(7, 20), remark="太行山中段荆条灌丛"),
    dict(id="ST12", name="滦平巴克什营荆条场", province="河北", city="承德", county="滦平县",
         lat=40.9340, lng=117.3330, nectar_type="vitex", coef=0.15,
         fs=(6, 10), fe=(7, 20), remark="燕山荆条，华北夏季主蜜源"),
    dict(id="ST13", name="密云太师屯荆条场", province="北京", city="北京", county="密云区",
         lat=40.5530, lng=117.1350, nectar_type="vitex", coef=0.15,
         fs=(6, 15), fe=(7, 25), remark="密云水库周边荆条"),
    dict(id="ST14", name="平顺太行大峡谷荆条场", province="山西", city="长治", county="平顺县",
         lat=36.1970, lng=113.4370, nectar_type="vitex", coef=0.15,
         fs=(6, 20), fe=(7, 30), remark="太行山西坡荆条"),
    dict(id="ST15", name="喀左大凌河荆条场", province="辽宁", city="朝阳", county="喀左县",
         lat=41.1240, lng=119.7440, nectar_type="vitex", coef=0.15,
         fs=(6, 25), fe=(8, 5), remark="辽西荆条"),
    dict(id="ST16", name="宁城黑里河荆条场", province="内蒙古", city="赤峰", county="宁城县",
         lat=41.6050, lng=119.3120, nectar_type="vitex", coef=0.14,
         fs=(7, 1), fe=(8, 10), remark="蒙东燕山北麓荆条"),
    dict(id="ST17", name="敦化黄泥河椴树场", province="吉林", city="延边", county="敦化市",
         lat=43.3720, lng=128.2420, nectar_type="linden", coef=0.25,
         fs=(7, 5), fe=(8, 15), remark="长白山林区紫椴/糠椴"),
    dict(id="ST18", name="饶河完达山椴树场", province="黑龙江", city="双鸭山", county="饶河县",
         lat=46.7980, lng=134.0250, nectar_type="linden", coef=0.25,
         fs=(7, 15), fe=(8, 25), remark="完达山椴树蜜核心产区，本季最北一站"),
]

# 打药作物/农药目录：(作物, 农药, 毒性, 持效天数)
SPRAY_CATALOG: list[tuple[str, str, str, int]] = [
    ("油菜", "噻虫嗪（种子/叶面）", "high", 12),
    ("油菜", "咪鲜胺", "low", 3),
    ("冬小麦", "噻虫嗪", "high", 14),
    ("冬小麦", "戊唑醇", "low", 5),
    ("苹果树", "高效氯氟氰菊酯", "high", 7),
    ("苹果树", "阿维菌素", "medium", 5),
    ("桃树", "吡虫啉", "high", 10),
    ("玉米", "氯虫苯甲酰胺", "medium", 7),
    ("露地蔬菜", "甲氨基阿维菌素苯甲酸盐", "high", 7),
    ("葡萄园", "代森锰锌", "low", 3),
    ("油菜", "高效氯氰菊酯", "high", 8),
    ("苹果树", "螺螨酯", "medium", 6),
]

# 三次花期变更（演练时间线中由协会在公告日通过接口发布）
FLOWER_CHANGES: list[dict[str, Any]] = [
    {
        "site_id": "ST01", "announce": (2, 18),
        "new_start": (2, 5), "new_end": (3, 15),
        "reason": "入冬以来气温偏高、光照充足，罗平油菜花期较常年提前约10天",
    },
    {
        "site_id": "ST04", "announce": (3, 10),
        "new_start": (3, 22), "new_end": (4, 22),
        "reason": "3月上旬遭遇倒春寒和连阴雨，汉中洋县油菜花期推迟约7天",
    },
    {
        "site_id": "ST12", "announce": (6, 1),
        "new_start": (6, 6), "new_end": (7, 16),
        "reason": "5月下旬持续高温，承德滦平荆条花期提前约4天",
    },
]

_SURNAMES = list("王李张刘陈杨赵黄周吴徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董潘袁蔡蒋余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤")
_GIVEN_CHARS = list("建国志强永军伟涛明超秀兰桂英华玉梅霞燕红鹏鑫浩宇轩俊杰德海长青林春山河田海龙虎峰岭贵富财宝仓满丰收安康宁远达成业昌盛荣萍珍凤玲丽娟敏静雪")


@dataclass
class SeasonPlan:
    year: int
    seed: int
    beekeepers: list[dict[str, Any]] = field(default_factory=list)
    sites: list[dict[str, Any]] = field(default_factory=list)
    reservations: list[dict[str, Any]] = field(default_factory=list)
    spray_plans: list[dict[str, Any]] = field(default_factory=list)
    flower_changes: list[dict[str, Any]] = field(default_factory=list)
    rng: random.Random | None = None

    def site_by_id(self, sid: str) -> dict[str, Any]:
        return next(s for s in self.sites if s["id"] == sid)


def _d(year: int, md: tuple[int, int]) -> date:
    return date(year, md[0], md[1])


def _make_name(rng: random.Random) -> str:
    return rng.choice(_SURNAMES) + "".join(rng.choice(_GIVEN_CHARS) for _ in range(rng.choice([1, 2])))


def _make_phone(rng: random.Random, used: set[str]) -> str:
    while True:
        phone = f"1{rng.choice([3,5,7,8,9])}{rng.randint(0,9)}{rng.randint(10_000_000, 99_999_999)}"
        if phone not in used:
            used.add(phone)
            return phone


def build_season_plan(year: int = YEAR_DEFAULT, n_beekeepers: int = 260,
                      seed: int = SEED_DEFAULT) -> SeasonPlan:
    rng = random.Random(seed)
    plan = SeasonPlan(year=year, seed=seed, rng=rng)
    used_phones: set[str] = set()

    # ---- 1) 蜂农名册 -------------------------------------------------------
    provinces = [t["province"] for t in SITE_TEMPLATES]
    # 意蜂转地户的家乡省份权重（产蜂大省/转地蜂农多）
    home_weights = [10, 8, 8, 9, 12, 6, 9, 5, 7, 6, 3, 4, 3, 4, 2, 3, 2, 2]
    yi_hive_choices = [60, 80, 90, 100, 120, 120, 150, 160, 180, 200]

    for i in range(1, n_beekeepers + 1):
        bid = f"BK{i:03d}"
        is_zhong = rng.random() < 0.28  # 约 28% 中蜂户
        if is_zhong:
            # 中蜂多为省内/短途，家乡就在沿线省份
            province = rng.choice(provinces)
            hive_count = rng.randint(20, 80)
        else:
            province = rng.choices(provinces, weights=home_weights, k=1)[0]
            hive_count = rng.choice(yi_hive_choices)
        # 找一个该省的场地县名作为家乡行政区
        home_county = next((t["county"] for t in SITE_TEMPLATES if t["province"] == province),
                          province)
        plan.beekeepers.append({
            "id": bid,
            "name": _make_name(rng),
            "phone": _make_phone(rng, used_phones),
            "province": province,
            "county": home_county,
            "bee_type": "zhong" if is_zhong else "yi",
            "hive_count": hive_count,
            "_home_county": home_county,
        })

    # ---- 2) 行程：意蜂走连续若干站的南→北路线，中蜂就近 1~2 站 -------------
    site_dates = {t["id"]: (_d(year, t["fs"]), _d(year, t["fe"])) for t in SITE_TEMPLATES}

    def add_reservation(bid: str, sid: str, entry: date, exit_: date, hives: int) -> None:
        plan.reservations.append({
            "beekeeper_id": bid, "site_id": sid,
            "entry_date": entry.isoformat(), "exit_date": exit_.isoformat(),
            "hives": hives,
        })

    def schedule_stay(template: dict[str, Any], entry: date,
                      prev_exit: date | None) -> tuple[date, date]:
        """按花期窗口安排一段停留。

        转场顺序是硬约束：若有上一站离场日，则进场不得早于
        「上一站离场 + 2~6 天转场间隔」。裁剪出场日期只会把 exit 收短，
        绝不把 entry 往回拉（否则会与上一站行程重叠）。
        """
        fs, fe = site_dates[template["id"]]
        if prev_exit is not None:
            gap = rng.randint(2, 6)
            entry = max(entry, prev_exit + timedelta(days=gap))
        entry = max(entry, fs - timedelta(days=6))
        stay = rng.randint(12, 24)
        exit_ = entry + timedelta(days=stay - 1)
        max_exit = fe + timedelta(days=6)  # 允许花期结束后留几天收尾转场
        if exit_ > max_exit:
            exit_ = max_exit
        # 至少 4 天停留；窗口过紧时以实际可安排天数为准（不再回拉进场）
        if exit_ < entry + timedelta(days=3):
            exit_ = entry + timedelta(days=3)
        return entry, exit_

    for bk in plan.beekeepers:
        bid = bk["id"]
        if bk["bee_type"] == "yi":
            # 两类意蜂转地户：约 35% 是从最南油菜一路追到北端椴树的长途全程队；
            # 其余按自己的行程在链条上取一段（中途加入/分段转地），使各场地负载更均衡
            if rng.random() < 0.35:
                length = rng.choice([5, 6])
                max_start = len(SITE_TEMPLATES) - length
                start = int(rng.triangular(0, max_start, 0))  # 基本从最南边起步
            else:
                length = rng.choices([3, 4, 5], weights=[4, 5, 2], k=1)[0]
                max_start = len(SITE_TEMPLATES) - length
                start = rng.randint(0, max_start)
            prev_exit: date | None = None
            for k in range(length):
                t = SITE_TEMPLATES[start + k]
                fs, _fe = site_dates[t["id"]]
                # 进场在花期前几天到花期前段之间错落拉开约三周，削平同期峰值
                desired_entry = fs + timedelta(days=rng.randint(-4, 16))
                entry, exit_ = schedule_stay(t, desired_entry, prev_exit)
                add_reservation(bid, t["id"], entry, exit_, bk["hive_count"])
                prev_exit = exit_
        else:
            # 中蜂：在家乡省份的场地就近放蜂（1~2 站，多站时按花期排序并留转场间隔）
            local = [t for t in SITE_TEMPLATES if t["province"] == bk["province"]]
            if not local:
                local = [rng.choice(SITE_TEMPLATES)]
            picks = rng.sample(local, k=min(len(local), 2 if rng.random() < 0.25 else 1))
            picks = sorted(picks, key=lambda t: site_dates[t["id"]][0])
            prev_exit = None
            for t in picks:
                fs, _fe = site_dates[t["id"]]
                desired_entry = fs + timedelta(days=rng.randint(0, 10))
                entry, exit_ = schedule_stay(t, desired_entry, prev_exit)
                # 中蜂短线停留更长一些
                if (exit_ - entry).days < 15:
                    exit_ = entry + timedelta(days=rng.randint(15, 30))
                add_reservation(bid, t["id"], entry, exit_, bk["hive_count"])
                prev_exit = exit_

    # ---- 3) 反推场地蜜源面积 / 核定箱数上限 -------------------------------
    peak_by_site: dict[str, int] = {}
    for t in SITE_TEMPLATES:
        specs = [(r["entry_date"], r["exit_date"], r["hives"])
                 for r in plan.reservations if r["site_id"] == t["id"]]
        peak_by_site[t["id"]] = rules.peak_concurrent_hives(specs)

    for t in SITE_TEMPLATES:
        fs, fe = site_dates[t["id"]]
        peak = peak_by_site[t["id"]]
        # 留 22% 余量；面积按 10 亩取整
        area = math.ceil(peak * 1.22 / t["coef"] / 10) * 10
        area = max(area, 50)
        plan.sites.append({
            "id": t["id"], "name": t["name"], "province": t["province"],
            "city": t["city"], "county": t["county"],
            "lat": t["lat"], "lng": t["lng"], "nectar_type": t["nectar_type"],
            "area_mu": float(area), "hives_per_mu": t["coef"],
            "spot_radius_km": 15.0, "buffer_km": 5.0,
            "flower_start": fs.isoformat(), "flower_end": fe.isoformat(),
            "season_year": year, "remark": t["remark"],
            "_planned_peak": peak,
        })

    # ---- 4) 打药计划 -------------------------------------------------------
    def add_spray(template: dict[str, Any], spray_date: date, lat: float, lng: float,
                  radius: float, catalog: tuple[str, str, str, int],
                  reporter_kind: str, reporter_name_override: str | None = None) -> None:
        crop, pesticide, toxicity, eff = catalog
        if reporter_name_override:
            reporter = reporter_name_override
        elif reporter_kind == "plant_protection":
            reporter = f"{template['county']}植保植检站"
        else:
            reporter = f"{_make_name(rng)}（{template['county']}农户）"
        phone = _make_phone(rng, used_phones)
        register_on = spray_date - timedelta(days=rng.randint(2, 12))
        register_on = max(register_on, date(year, 1, 25))
        plan.spray_plans.append({
            "id": f"SP{len(plan.spray_plans) + 1:02d}",
            "reporter_kind": reporter_kind,
            "reporter_name": reporter,
            "phone": phone,
            "province": template["province"], "county": template["county"],
            "crop": crop, "pesticide": pesticide, "toxicity": toxicity,
            "spray_date": spray_date.isoformat(), "efficacy_days": eff,
            "radius_km": round(radius, 1),
            "lat": round(lat, 6), "lng": round(lng, 6),
            "registered_at": register_on.isoformat(),
            "note": f"演练数据：{'植保站统一防治' if reporter_kind == 'plant_protection' else '农户自主用药'}",
        })

    # 4a) 每块场地至少 1 条命中计划；繁忙场地再加 1 条
    extra_sites = {"ST01", "ST03", "ST04", "ST07", "ST09", "ST12", "ST13", "ST16"}
    for t in SITE_TEMPLATES:
        fs, fe = site_dates[t["id"]]
        spray_date = fs + timedelta(days=rng.randint(7, max(9, (fe - fs).days - 6)))
        dist = rng.uniform(0.7, 4.0)
        bearing = rng.uniform(0, 360)
        lat, lng = offset_point(t["lat"], t["lng"], dist, bearing)
        radius = max(rng.choice([4.5, 5.0, 5.0, 6.0, 7.0]), round(dist + 0.5, 1))
        catalog = rng.choice(SPRAY_CATALOG)
        kind = "plant_protection" if rng.random() < 0.45 else "farmer"
        add_spray(t, spray_date, lat, lng, radius, catalog, kind)
        if t["id"] in extra_sites:
            spray_date2 = fs + timedelta(days=rng.randint(12, max(13, (fe - fs).days - 3)))
            dist2 = rng.uniform(0.8, 4.5)
            lat2, lng2 = offset_point(t["lat"], t["lng"], dist2, rng.uniform(0, 360))
            radius2 = max(rng.choice([4.0, 5.0, 6.0]), round(dist2 + 0.5, 1))
            add_spray(t, spray_date2, lat2, lng2, radius2,
                      rng.choice(SPRAY_CATALOG),
                      "plant_protection" if rng.random() < 0.5 else "farmer")

    # 4b) 6 条远离所有场地的计划（系统应判定不命中、不发通知）
    all_site_coords = [(t["lat"], t["lng"]) for t in SITE_TEMPLATES]
    for _ in range(6):
        base = rng.choice(SITE_TEMPLATES)
        catalog = rng.choice(SPRAY_CATALOG)
        radius = rng.choice([3.0, 4.0, 5.0])
        lat = lng = 0.0
        for _try in range(30):
            dist = rng.uniform(28, 55)
            lat, lng = offset_point(base["lat"], base["lng"], dist, rng.uniform(0, 360))
            if all(rules.haversine_km(lat, lng, slat, slng) > radius + 1
                   for slat, slng in all_site_coords):
                break
        spray_date = date(year, rng.randint(3, 8), rng.randint(1, 28))
        kind = "farmer" if rng.random() < 0.6 else "plant_protection"
        add_spray(base, spray_date, lat, lng, radius, catalog, kind,
                  reporter_name_override=f"{_make_name(rng)}（{base['county']}周边农户）")

    # ---- 5) 花期变更事件 ---------------------------------------------------
    for ch in FLOWER_CHANGES:
        plan.flower_changes.append({
            "site_id": ch["site_id"],
            "announce_date": _d(year, ch["announce"]).isoformat(),
            "flower_start": _d(year, ch["new_start"]).isoformat(),
            "flower_end": _d(year, ch["new_end"]).isoformat(),
            "reason": ch["reason"],
        })

    return plan


def plan_summary(plan: SeasonPlan) -> dict[str, Any]:
    return {
        "year": plan.year,
        "beekeepers": len(plan.beekeepers),
        "yi": sum(1 for b in plan.beekeepers if b["bee_type"] == "yi"),
        "zhong": sum(1 for b in plan.beekeepers if b["bee_type"] == "zhong"),
        "sites": len(plan.sites),
        "provinces": sorted({s["province"] for s in plan.sites}),
        "reservations": len(plan.reservations),
        "spray_plans": len(plan.spray_plans),
        "flower_changes": len(plan.flower_changes),
        "peak_by_site": {s["id"]: s["_planned_peak"] for s in plan.sites},
        "capacity_by_site": {s["id"]: int(math.floor(s["area_mu"] * s["hives_per_mu"]))
                             for s in plan.sites},
    }


if __name__ == "__main__":  # 便于单独检查生成数据
    p = build_season_plan()
    import json
    print(json.dumps(plan_summary(p), ensure_ascii=False, indent=2))
