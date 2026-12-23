# backend/memory/time_parser.py
"""把中文时间表达解析成绝对日期。LLM 只负责识别，计算在这里。"""

import re
from datetime import datetime, timedelta

_WEEKDAY_MAP = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
}

_PERIOD_HOUR = {"上午": 0, "早": 0, "中午": 0, "下午": 12, "晚上": 12, "晚": 12}


def _parse_date_base(h: str, now: datetime) -> datetime | None:
    """解析日期部分，返回那一天的 00:00。解析失败返回 None。"""
    # 今天 / 今晚
    if "今天" in h or "今晚" in h:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    # 明天 / 明早 / 明晚
    if "明天" in h or "明早" in h or "明晚" in h:
        return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    # 大后天 / 后天
    if "大后天" in h:
        return (now + timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)
    if "后天" in h:
        return (now + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)

    # N天后
    m = re.search(r"(\d+)\s*天后", h)
    if m:
        days = int(m.group(1))
        if 0 < days <= 365:
            return (now + timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)

    # 下周X / 这周X / 周X
    for prefix, week_offset in [("下周", 1), ("这周", 0), ("本周", 0), ("周", 0)]:
        m = re.search(prefix + r"([一二三四五六日天])", h)
        if not m:
            continue
        target_wd = _WEEKDAY_MAP[m.group(1)]
        current_wd = now.weekday()
        if prefix == "周":
            delta = target_wd - current_wd
            if delta <= 0:
                delta += 7
        else:
            base_monday = now - timedelta(days=current_wd) + timedelta(weeks=week_offset)
            target_date = base_monday + timedelta(days=target_wd)
            delta = (target_date - now).days
        if delta < 0:
            continue
        target = (now + timedelta(days=max(delta, 1))).replace(hour=0, minute=0, second=0, microsecond=0)
        return target

    # 下个月X日
    m = re.search(r"下个月(\d{1,2})[日号]", h)
    if m:
        day = int(m.group(1))
        year, month = now.year, now.month + 1
        if month > 12:
            year, month = year + 1, 1
        try:
            return datetime(year, month, day, 0, 0, 0)
        except ValueError:
            return None

    # N月X日
    m = re.search(r"(\d{1,2})月(\d{1,2})[日号]", h)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        year = now.year
        if month < now.month or (month == now.month and day < now.day):
            year += 1
        try:
            return datetime(year, month, day, 0, 0, 0)
        except ValueError:
            return None

    # 月底 / 下月初
    if "月底" in h:
        if now.month == 12:
            next_month = datetime(now.year + 1, 1, 1)
        else:
            next_month = datetime(now.year, now.month + 1, 1)
        return (next_month - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if "下月初" in h:
        if now.month == 12:
            return datetime(now.year + 1, 1, 1, 0, 0, 0)
        return datetime(now.year, now.month + 1, 1, 0, 0, 0)

    return None


def _parse_time_of_day(h: str) -> tuple[int, int] | None:
    """解析时间部分，返回 (hour, minute)。没有具体时间返回 None。"""
    m = re.search(r"(上午|早|中午|下午|晚上|晚)?\s*(\d{1,2})\s*点\s*(\d{1,2})?\s*分?", h)
    if not m:
        return None
    period = m.group(1) or ""
    hour = int(m.group(2))
    minute = int(m.group(3)) if m.group(3) else 0
    if period in ("下午", "晚上", "晚") and hour < 12:
        hour += 12
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return (hour, minute)
    return None


def parse_time_hint(hint: str) -> str | None:
    """
    解析时间表达，返回 ISO 格式的 expires_at。解析失败或时间已过返回 None。

    "今天下午2点" → 今天 14:00
    "今天"       → 今天结束（明天 0 点）
    "明天上午10点" → 明天 10:00
    "12月12日"   → 12月12日 00:00
    """
    if not hint or not hint.strip():
        return None

    now = datetime.now()
    h = hint.strip()

    base = _parse_date_base(h, now)
    tod = _parse_time_of_day(h)

    # 只有时间没有日期（"下午3点"）→ 默认今天
    if base is None and tod is not None:
        base = now.replace(hour=0, minute=0, second=0, microsecond=0)

    if base is None:
        return None

    if tod is not None:
        target = base.replace(hour=tod[0], minute=tod[1])
        # 纯时间（没日期词）且已过 → 顺延到明天
        if target <= now:
            if _parse_date_base(h, now) is None:
                target = target + timedelta(days=1)
            else:
                return None
        return target.isoformat()

    return base.replace(hour=23, minute=59, second=59, microsecond=0).isoformat()

def parse_advance_hint(hint: str | None) -> int | None:
    """解析提前量表达，返回分钟数。
    "提前30分钟" → 30
    "提前1小时" → 60
    "提前一天" → 1440
    "提前半小时" → 30
    没提到提前量 → None
    """
    if not hint or not isinstance(hint, str):
        return None
    t = hint.strip()
    if not t:
        return None

    # "提前X分钟" / "X分钟前"
    m = re.search(r"提前\s*(\d+)\s*分钟", t) or re.search(r"(\d+)\s*分钟前", t)
    if m:
        return int(m.group(1))

    # "提前X(个)小时"
    m = re.search(r"提前\s*(\d+)\s*(?:个)?小时", t) or re.search(r"(\d+)\s*(?:个)?小时前", t)
    if m:
        return int(m.group(1)) * 60

    # "提前X天"
    m = re.search(r"提前\s*(\d+)\s*天", t) or re.search(r"(\d+)\s*天前", t)
    if m:
        return int(m.group(1)) * 1440

    # 中文数词表达
    if "半小时" in t or "半个小时" in t:
        return 30
    if "一小时" in t or "一个小时" in t or "1小时" in t:
        return 60
    if "一天" in t or "1天" in t:
        return 1440

    return None