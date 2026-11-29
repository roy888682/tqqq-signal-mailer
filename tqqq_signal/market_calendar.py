"""미국 증시(NYSE) 거래일·휴장일과 시간대 계산.

외부 패키지(tzdata) 없이도 Windows·Linux·macOS 어디서나 같게 동작하도록
미국 동부 시간의 서머타임 규칙(2007년 이후)을 직접 계산합니다.
한국 시간(KST)은 서머타임이 없어 UTC+9로 고정입니다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Optional

UTC = timezone.utc
KST = timezone(timedelta(hours=9), "KST")

SESSION_CLOSE_ET = time(16, 0)          # 정규장 마감(미국 동부 시간)
CLOSE_BUFFER = timedelta(minutes=15)    # 종가 확정과 데이터 반영을 기다리는 여유

WEEKDAY_KO = "월화수목금토일"

# 정규 규칙으로 계산할 수 없는 임시 휴장일(국가 애도일·재난 등).
SPECIAL_CLOSURES = {
    date(2012, 10, 29): "허리케인 샌디",
    date(2012, 10, 30): "허리케인 샌디",
    date(2018, 12, 5): "조지 H. W. 부시 전 대통령 국가 애도일",
    date(2025, 1, 9): "지미 카터 전 대통령 국가 애도일",
}


# ── 날짜 계산 도우미 ────────────────────────────────────────────────────────
def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """year년 month월의 n번째 weekday(월=0 … 일=6)."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def last_weekday(year: int, month: int, weekday: int) -> date:
    """year년 month월의 마지막 weekday."""
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def easter_sunday(year: int) -> date:
    """그레고리력 부활절(Meeus/Jones/Butcher 알고리즘)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(d: date) -> date:
    """토요일 공휴일은 금요일, 일요일 공휴일은 월요일에 쉽니다."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=128)
def nyse_holidays(year: int) -> dict:
    """해당 연도 NYSE 전일 휴장일 {날짜: 이름}."""
    h: dict = {}
    new_year = date(year, 1, 1)
    if new_year.weekday() == 6:
        h[new_year + timedelta(days=1)] = "새해 첫날(대체 휴장)"
    elif new_year.weekday() <= 4:
        h[new_year] = "새해 첫날"
    # 1월 1일이 토요일이면 NYSE는 전년도 12월 31일(금)에 쉬지 않습니다.
    h[nth_weekday(year, 1, 0, 3)] = "마틴 루서 킹 주니어 데이"
    h[nth_weekday(year, 2, 0, 3)] = "대통령의 날"
    h[easter_sunday(year) - timedelta(days=2)] = "성금요일"
    h[last_weekday(year, 5, 0)] = "메모리얼 데이"
    if year >= 2022:
        h[_observed(date(year, 6, 19))] = "준틴스"
    h[_observed(date(year, 7, 4))] = "독립기념일"
    h[nth_weekday(year, 9, 0, 1)] = "노동절"
    h[nth_weekday(year, 11, 3, 4)] = "추수감사절"
    h[_observed(date(year, 12, 25))] = "크리스마스"
    for d, name in SPECIAL_CLOSURES.items():
        if d.year == year:
            h[d] = name
    return h


def holiday_name(d: date) -> Optional[str]:
    return nyse_holidays(d.year).get(d)


def early_close(d: date) -> bool:
    """13:00(동부) 조기 폐장일: 추수감사절 다음 날, 평일 크리스마스이브, 독립기념일 전날(7/3, 월–목)."""
    if not is_trading_day(d):
        return False
    if d == nth_weekday(d.year, 11, 3, 4) + timedelta(days=1):
        return True
    if d.month == 12 and d.day == 24:
        return True
    return d.month == 7 and d.day == 3 and d.weekday() <= 3


def session_close_et(d: date) -> time:
    return time(13, 0) if early_close(d) else SESSION_CLOSE_ET


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and holiday_name(d) is None


def previous_trading_day(d: date) -> date:
    x = d - timedelta(days=1)
    while not is_trading_day(x):
        x -= timedelta(days=1)
    return x


def next_trading_day(d: date) -> date:
    x = d + timedelta(days=1)
    while not is_trading_day(x):
        x += timedelta(days=1)
    return x


def last_trading_day_of_week(d: date) -> Optional[date]:
    """d가 속한 주(월~금)의 마지막 거래일. 그 주가 통째로 휴장이면 None."""
    monday = d - timedelta(days=d.weekday())
    for k in range(4, -1, -1):
        x = monday + timedelta(days=k)
        if is_trading_day(x):
            return x
    return None


def last_trading_day_of_month(d: date) -> Optional[date]:
    nxt = date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)
    x = nxt - timedelta(days=1)
    while x.month == d.month:
        if is_trading_day(x):
            return x
        x -= timedelta(days=1)
    return None


# ── 시간대 ─────────────────────────────────────────────────────────────────
def eastern_offset(moment_utc: datetime) -> timedelta:
    """미국 동부 시간의 UTC 오프셋(서머타임: 3월 둘째 일요일 02:00 ~ 11월 첫째 일요일 02:00)."""
    y = moment_utc.year
    dst_start = datetime.combine(nth_weekday(y, 3, 6, 2), time(7, 0), UTC)   # 02:00 EST = 07:00 UTC
    dst_end = datetime.combine(nth_weekday(y, 11, 6, 1), time(6, 0), UTC)    # 02:00 EDT = 06:00 UTC
    return timedelta(hours=-4) if dst_start <= moment_utc < dst_end else timedelta(hours=-5)


def to_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("시간대 정보가 없는 datetime 입니다(UTC 또는 KST를 지정하세요).")
    return moment.astimezone(UTC)


def to_eastern(moment: datetime) -> datetime:
    m = to_utc(moment)
    offset = eastern_offset(m)
    name = "EDT" if offset == timedelta(hours=-4) else "EST"
    return m.astimezone(timezone(offset, name))


def to_kst(moment: datetime) -> datetime:
    return to_utc(moment).astimezone(KST)


# ── 이번 실행이 다룰 거래일 ─────────────────────────────────────────────────
@dataclass(frozen=True)
class SessionInfo:
    now_utc: datetime
    now_et: datetime
    now_kst: datetime
    target: date              # 이번 실행이 다루려는 미국 평일(장 마감 전이면 전날, 주말이면 금요일)
    holiday: Optional[str]    # target이 평일 휴장일이면 그 이름
    expected: date            # 데이터에 들어 있어야 할 최신 거래일
    next_session: date        # 다음 거래일(시가 집행일)


def session_info(now: datetime) -> SessionInfo:
    """실행 시각 기준으로 '마감된 최신 미국 거래일'과 휴장 여부를 계산합니다.

    예) 화요일 08:00 KST = 월요일 18:00/19:00 ET → 월요일 장이 대상.
        월요일이 휴장(예: 대통령의 날)이면 holiday 에 이름이 들어가고, 최신 거래일은 직전 금요일입니다.
    """
    now_utc = to_utc(now)
    now_et = to_eastern(now_utc)
    d = now_et.date()
    close_dt = datetime.combine(d, session_close_et(d), now_et.tzinfo) + CLOSE_BUFFER
    if now_et < close_dt:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    name = holiday_name(d)
    expected = d if name is None else previous_trading_day(d)
    return SessionInfo(now_utc, now_et, to_kst(now_utc), d, name, expected, next_trading_day(expected))


# ── 표시 형식 ──────────────────────────────────────────────────────────────
def fmt_md(d: date) -> str:
    """11/25(수)"""
    return f"{d.month}/{d.day}({WEEKDAY_KO[d.weekday()]})"


def fmt_ymd(d: date) -> str:
    """2026-11-25(수)"""
    return f"{d.isoformat()}({WEEKDAY_KO[d.weekday()]})"
