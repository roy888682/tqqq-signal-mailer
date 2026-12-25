"""'지금 사면?' 계산: 오늘과 비슷했던 지난날에 샀다면 한 달 뒤 어떻게 됐는지 세고, 그 숫자로 하나를 고릅니다.

- 비슷한 날: 아래 두 가지가 오늘과 가장 가까운 1,000일입니다(한 달 뒤 결과를 이미 아는 날만).
    ① 방향   = QQQ 종가 ÷ 200일 평균
    ② 흔들림 = 최근 20일 동안 하루하루 얼마나 출렁였는지(실현변동성)
- 결과: 그날 종가에 사서 한 달(21거래일) 뒤의 값. 배당은 넣고 세금·수수료·환율은 넣지 않습니다.
- QLD(2006년)·TQQQ(2010년)가 생기기 전 날은 QQQ의 하루 변화에 2배·3배를 곱하고 비용을 뺀 값으로 채웁니다.
  그래야 2000년과 2008년의 큰 폭락도 셈에 들어갑니다.
- 고르는 법: 오른 날이 떨어진 날보다 많고, 한 달 만에 10% 넘게 떨어진 날이 100번 중 15번 이하인 것 가운데
  가장 크게 움직이는 것. 가장 얌전한 QQQ는 오른 날이 더 많기만 하면 됩니다. QQQ마저 아니면 아무것도 고르지 않습니다.
"""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from statistics import fmean, pstdev
from typing import Iterable, Optional

from . import indicators as ind
from .data_sources import ETF_SYMBOLS, DataError
from .strategy import LEVERAGE

NOTHING = "없음"                          # 아무것도 추천하지 않는 날의 답
HISTORY_START = date(1999, 3, 1)          # QQQ 는 1999-03-10 에 생겼습니다.

MONTH = 21                                # 한 달 = 21거래일
SIMILAR_DAYS = 1000                       # 세어 볼 비슷한 날의 수(적으면 우연에 휘둘려 오히려 덜 맞습니다)
MIN_DAYS = 100                            # 비슷한 날이 이보다 적으면 답을 내지 않음
BIG_DROP = 10                             # '뚝 떨어짐' = 한 달 만에 10% 넘게 하락
RISK_LIMIT = 15                           # 뚝 떨어진 적이 100번 중 이보다 많으면 QLD·TQQQ 는 고르지 않음

SMA_LEN, SHAKE_LEN = 200, 20
OLD_RATE, OLD_FEE = 3.0, 0.95             # ETF 가 없던 날을 채울 때 쓰는 연 차입금리·보수(%)


@dataclass
class Chance:
    """한 종목을 오늘과 비슷했던 날에 샀을 때 한 달 뒤의 결과."""
    symbol: str
    up: int                               # 100번 중 오른 횟수
    big_drop: int                         # 100번 중 10% 넘게 떨어진 횟수
    gain: float                           # 오른 날들의 평균(%)
    loss: float                           # 떨어진 날들의 평균(%, 양수로 적음)
    average: float                        # 모두 더해 나눈 평균(%)
    usual_up: int                         # 비슷한 날을 고르지 않고 아무 날이나 샀을 때 100번 중 오른 횟수

    @property
    def down(self) -> int:
        return 100 - self.up


@dataclass
class Outlook:
    day: date                             # 이날 종가까지의 기록으로 셈
    answer: str                           # TQQQ | QLD | QQQ | 없음
    chances: dict                         # 종목 → Chance
    days: int                             # 세어 본 비슷한 날 수
    since: int                            # 찾아본 첫해
    gap: float                            # QQQ 종가가 200일 평균보다 몇 % 높은가(낮으면 음수)
    shake: float                          # 최근 20일 흔들림(연율 %)
    shake_rank: float                     # 지난날 가운데 오늘보다 잔잔했던 날의 비율(0~1)

    @property
    def percent(self) -> int:
        """답 옆에 적는 %: 사는 날은 오를 가능성, 쉬는 날은 (가장 얌전한 QQQ도) 떨어질 가능성."""
        return self.chances["QQQ"].down if self.answer == NOTHING else self.chances[self.answer].up


@dataclass
class History:
    dates: list
    looks: list                           # 날마다 (방향, 흔들림의 로그). 앞쪽 200일은 None
    worth: dict                           # 종목 → 첫날 1원이 날마다 얼마가 됐는지


def read_history(etfs: dict) -> History:
    q = etfs["QQQ"]
    average = ind.sma(q.closes, SMA_LEN)
    shake = ind.rolling_vol(q.closes, SHAKE_LEN)
    looks = [None if a is None or v is None else (c / a * 100.0, math.log(max(v, 0.01)))
             for c, a, v in zip(q.closes, average, shake)]
    return History(q.dates, looks, {sym: _worth(etfs[sym], q) for sym in ETF_SYMBOLS})


def _worth(s, qqq) -> list:
    """날마다 1원이 얼마가 됐는지(배당 포함). 아직 그 ETF 가 없던 날은 QQQ 의 하루 변화로 채웁니다."""
    real = dict(zip(s.dates, s.total_return_closes()))
    q, times = qqq.total_return_closes(), LEVERAGE[s.symbol]
    cost = ((times - 1) * OLD_RATE + OLD_FEE) / 100 / 252
    out = [1.0]
    for i in range(1, len(qqq.dates)):
        before, after = real.get(qqq.dates[i - 1]), real.get(qqq.dates[i])
        move = after / before if before and after else 1 + times * (q[i] / q[i - 1] - 1) - cost
        out.append(out[-1] * move)
    return out


def outlook(h: History, as_of: Optional[date] = None, skip: Iterable = ()) -> Outlook:
    """as_of(기본: 마지막 날)까지의 기록만으로 셉니다. skip 에 넣은 종목은 고르지 않습니다(이미 너무 많이 가진 경우)."""
    today = len(h.dates) - 1 if as_of is None else bisect_right(h.dates, as_of) - 1
    pool = [i for i in range(today - MONTH + 1) if h.looks[i]]
    count = min(SIMILAR_DAYS, len(pool) // 2)
    if count < MIN_DAYS:
        raise DataError(f"지난 기록이 모자라 오를 가능성을 셀 수 없습니다(쓸 수 있는 날 {len(pool)}일).")
    here = h.looks[today]
    scale = [pstdev(column) or 1.0 for column in zip(*(h.looks[i] for i in pool))]
    near = sorted(pool, key=lambda i: sum(((x - y) / k) ** 2 for x, y, k in zip(h.looks[i], here, scale)))[:count]
    chances = {sym: _count(sym, worth, near, pool) for sym, worth in h.worth.items()}
    calmer = sum(h.looks[i][1] < here[1] for i in pool) / len(pool)
    return Outlook(h.dates[today], _choose(chances, set(skip)), chances, count, h.dates[pool[0]].year, here[0] - 100.0,
                   math.exp(here[1]), calmer)


def _times(count: int, total: int) -> int:
    """100번 중 몇 번인가(0.5 는 올림)."""
    return math.floor(100 * count / total + 0.5)


def _month_later(worth: list, i: int) -> float:
    """i 번째 날에 사서 한 달 뒤 얼마나 늘었는지. 값이 그대로인 날이 계산 찌꺼기(0.0000000000000002)로 '올랐다'가 되지 않게 다듬습니다."""
    return round(worth[i + MONTH] / worth[i] - 1, 9)


def _count(sym: str, worth: list, near: list, pool: list) -> Chance:
    results = [_month_later(worth, i) for i in near]
    ups, downs = [r for r in results if r > 0], [r for r in results if r <= 0]
    return Chance(
        sym,
        up=min(99, max(1, _times(len(ups), len(results)))),       # 앞날에 '반드시'는 없으므로 0%·100% 라고 적지 않습니다.
        big_drop=_times(sum(r < -BIG_DROP / 100 for r in results), len(results)),
        gain=100 * fmean(ups) if ups else 0.0, loss=-100 * fmean(downs) if downs else 0.0, average=100 * fmean(results),
        usual_up=_times(sum(_month_later(worth, i) > 0 for i in pool), len(pool)))


def _choose(chances: dict, skip: set) -> str:
    """메일에 적히는 숫자(반올림한 값)로 정해서, 읽는 사람이 숫자만 보고도 답을 따라갈 수 있게 합니다."""
    if chances["QQQ"].up <= 50:
        return NOTHING
    good = [sym for sym, c in chances.items()
            if sym == "QQQ" or (sym not in skip and c.up > 50 and c.big_drop <= RISK_LIMIT)]
    return max(good, key=LEVERAGE.get)
