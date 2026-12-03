"""地理计算：球面距离、方位偏移、终端中英文宽度对齐。"""

from __future__ import annotations

import math
import unicodedata

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """两点间大圆距离（公里）。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def offset_point(lat: float, lng: float, distance_km: float, bearing_deg: float) -> tuple[float, float]:
    """从 (lat, lng) 沿 bearing 方位移动 distance_km 后的坐标。"""
    bearing = math.radians(bearing_deg)
    d = distance_km / EARTH_RADIUS_KM
    p1 = math.radians(lat)
    l1 = math.radians(lng)
    p2 = math.asin(
        math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(bearing)
    )
    l2 = l1 + math.atan2(
        math.sin(bearing) * math.sin(d) * math.cos(p1),
        math.cos(d) - math.sin(p1) * math.sin(p2),
    )
    return math.degrees(p2), math.degrees(l2)


def display_width(text: object) -> int:
    """字符串在等宽终端中的显示宽度（中文/全角按 2 列）。"""
    total = 0
    for ch in str(text):
        total += 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
    return total


def pad(text: object, width: int) -> str:
    """按显示宽度右侧补空格。"""
    s = str(text)
    return s + " " * max(0, width - display_width(s))


def truncate(text: object, width: int) -> str:
    """按显示宽度截断，超出加省略号。"""
    s = str(text)
    if display_width(s) <= width:
        return s
    out = ""
    w = 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
        if w + cw > width - 1:
            return out + "…"
        out += ch
        w += cw
    return out
