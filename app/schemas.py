"""HTTP 请求体模型（Pydantic v2）。响应统一由 services 返回 dict。"""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

BeeType = Literal["yi", "zhong"]
NectarType = Literal["rape", "locust", "vitex", "linden"]
Toxicity = Literal["low", "medium", "high"]


class BeekeeperCreate(BaseModel):
    id: Optional[str] = Field(default=None, description="蜂农编号，不传则自动生成 BKxxx")
    name: str = Field(min_length=1, max_length=50, description="蜂农姓名")
    phone: Optional[str] = Field(default=None, max_length=20)
    province: str = Field(min_length=2, max_length=20, description="所属省份/协会")
    county: Optional[str] = Field(default=None, max_length=50)
    bee_type: BeeType = Field(description="yi=意蜂(西方蜜蜂)，zhong=中蜂(中华蜜蜂)")
    hive_count: int = Field(ge=1, le=5000, description="自家蜂群箱数")


class SiteCreate(BaseModel):
    id: Optional[str] = Field(default=None, description="场地编号，不传则自动生成 STxx")
    name: str = Field(min_length=2, max_length=80)
    province: str = Field(min_length=2, max_length=20)
    city: Optional[str] = Field(default=None, max_length=30)
    county: Optional[str] = Field(default=None, max_length=30)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    nectar_type: NectarType
    area_mu: float = Field(gt=0, le=10_000_000, description="蜜源面积（亩）")
    hives_per_mu: Optional[float] = Field(
        default=None, gt=0, le=10,
        description="每亩核定承载箱数；不传按蜜源种类取全省默认系数",
    )
    spot_radius_km: float = Field(default=10.0, gt=0, le=100)
    buffer_km: float = Field(default=5.0, gt=0, le=100, description="周边打药通报规定范围")
    flower_start: date
    flower_end: date
    season_year: int = Field(default=2027, ge=2000, le=2100)
    remark: Optional[str] = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _check_dates(self):
        if self.flower_end < self.flower_start:
            raise ValueError("flower_end 不能早于 flower_start")
        return self


class FlowerWindowUpdate(BaseModel):
    flower_start: date
    flower_end: date
    reason: str = Field(min_length=2, max_length=200, description="调整原因，如暖冬提前/倒春寒推迟")
    announce_date: Optional[date] = Field(default=None, description="协会公告日，默认今天")

    @model_validator(mode="after")
    def _check_dates(self):
        if self.flower_end < self.flower_start:
            raise ValueError("flower_end 不能早于 flower_start")
        return self


class ReservationCreate(BaseModel):
    beekeeper_id: str
    site_id: str
    entry_date: date
    exit_date: date
    hives: Optional[int] = Field(default=None, ge=1, le=5000, description="本笔投放箱数，默认取蜂农登记箱数")
    lat: Optional[float] = Field(default=None, ge=-90, le=90, description="蜂场摆放点纬度；不传由系统自动分配")
    lng: Optional[float] = Field(default=None, ge=-180, le=180)
    note: Optional[str] = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _check_dates_and_coords(self):
        if self.exit_date < self.entry_date:
            raise ValueError("exit_date 不能早于 entry_date")
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat 与 lng 必须同时提供或同时省略")
        return self


class ReservationUpdate(BaseModel):
    entry_date: Optional[date] = None
    exit_date: Optional[date] = None
    hives: Optional[int] = Field(default=None, ge=1, le=5000)
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lng: Optional[float] = Field(default=None, ge=-180, le=180)
    note: Optional[str] = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _check(self):
        if self.entry_date and self.exit_date and self.exit_date < self.entry_date:
            raise ValueError("exit_date 不能早于 entry_date")
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat 与 lng 必须同时提供或同时省略")
        return self


class ReconfirmRequest(BaseModel):
    action: Literal["confirm", "adjust"] = Field(
        default="confirm",
        description="confirm=按原行程确认；adjust=按新花期调整进出日期（需给新日期）",
    )
    entry_date: Optional[date] = None
    exit_date: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=300)
    event_date: Optional[date] = Field(
        default=None, description="确认操作发生日期（演练/补录时钟用），默认当天")

    @model_validator(mode="after")
    def _check_adjust(self):
        if self.action == "adjust":
            if self.entry_date is None or self.exit_date is None:
                raise ValueError("adjust 时必须提供 entry_date 与 exit_date")
            if self.exit_date < self.entry_date:
                raise ValueError("exit_date 不能早于 entry_date")
        return self


class SprayPlanCreate(BaseModel):
    id: Optional[str] = None
    reporter_kind: Literal["farmer", "plant_protection"] = "farmer"
    reporter_name: str = Field(min_length=1, max_length=60)
    phone: Optional[str] = Field(default=None, max_length=20)
    province: Optional[str] = Field(default=None, max_length=20)
    county: Optional[str] = Field(default=None, max_length=30)
    crop: str = Field(min_length=1, max_length=40, description="打药作物")
    pesticide: str = Field(min_length=1, max_length=60, description="农药名称")
    toxicity: Toxicity = "medium"
    spray_date: date
    efficacy_days: int = Field(ge=1, le=60, description="药效/持效期天数")
    radius_km: float = Field(gt=0, le=100, description="周边通报影响半径（公里）")
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    registered_at: Optional[date] = Field(default=None, description="登记日期，默认今天")
    note: Optional[str] = Field(default=None, max_length=300)


class DispatchRequest(BaseModel):
    as_of: date = Field(description="调度扫描的模拟当前日期；发送 notify_date <= as_of 的待发通知")
