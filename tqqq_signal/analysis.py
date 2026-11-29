"""세 ETF의 가격 관계와 레버리지 비용(참고 지표).

일일 리셋 레버리지 ETF의 근사식(Avellaneda & Zhang, 2010):
    ln(TQQQ 기말/기초) ≈ 3·ln(QQQ 기말/기초) − 3σ²t − 2rt − 보수·t
    ln(QLD  기말/기초) ≈ 2·ln(QQQ 기말/기초) −  σ²t −  rt − 보수·t
- 사후 비용: 실제 TQQQ 로그수익률 − 3×QQQ 로그수익률 (이미 치른 변동성·차입 비용)
- 사전 예측: VXN으로 본 앞으로의 변동성 σ ≈ 0.87 × VXN
- 켈리 경계: 3배가 2배보다 유리하려면 초과 기대수익 μ−r > 2.5σ², 2배가 1배보다 유리하려면 > 1.5σ²
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from . import indicators as ind
from .data_sources import ETF_SYMBOLS, Series

VXN_TO_REALIZED = 0.87        # 실현변동성 ≈ 0.87 × VXN (2004–2026 평균, 문서 3절)
EXPENSE_RATIO = {"QQQ": 0.0020, "QLD": 0.0095, "TQQQ": 0.0084}   # 연 보수(운용사 공시 기준, 바뀔 수 있음)
PERIODS = (("1개월", 21), ("3개월", 63), ("1년", 252))


@dataclass
class Quote:
    symbol: str
    d: date
    close: float
    change_pct: Optional[float]
    returns: dict                 # {"1개월": %, ...} 수정종가(배당 포함) 기준, 없으면 종가 기준
    source: str
    total_return: bool            # 수익률이 배당 포함 기준인가


@dataclass
class Relationship:
    quotes: dict
    common_date: Optional[date]
    day_multiple: dict = field(default_factory=dict)     # 그날 수익률 ÷ QQQ 수익률
    cost_20d: dict = field(default_factory=dict)         # % (로그): 실제 − 배율×QQQ
    cost_1y: dict = field(default_factory=dict)
    implied_vol_20d: Optional[float] = None              # TQQQ 20일 비용에서 역산한 연 실현변동성(%)
    hv20: Optional[float] = None                         # QQQ 20일 실현변동성(%)
    vxn: Optional[float] = None
    sigma: Optional[float] = None                        # 0.87 × VXN (%)
    drag: dict = field(default_factory=dict)             # 연 변동성 비용(로그 %): TQQQ 3σ², QLD σ²
    financing: dict = field(default_factory=dict)        # 연 차입비용(%): TQQQ 2r, QLD r
    kelly_3v2: Optional[float] = None                    # 3배 > 2배에 필요한 μ−r (%)
    kelly_2v1: Optional[float] = None                    # 2배 > 1배에 필요한 μ−r (%)
    tqqq_disp: Optional[float] = None                    # TQQQ 자체 200일 이격도(참고)
    short_rate: float = 3.9


def _quote(s: Series) -> Quote:
    closes = s.closes
    tr = s.total_return_closes()
    change = ind.pct_change(closes[-2], closes[-1]) if len(closes) >= 2 else None
    rets = {}
    for label, n in PERIODS:
        if len(tr) > n:
            rets[label] = ind.pct_change(tr[-1 - n], tr[-1])
    return Quote(s.symbol, s.last_date, s.last_close, change, rets, s.source, s.adjusted is not None)


def build_relationship(etfs: dict, vxn: Optional[float], short_rate_pct: float = 3.9) -> Relationship:
    quotes = {sym: _quote(etfs[sym]) for sym in ETF_SYMBOLS if sym in etfs}
    rel = Relationship(quotes=quotes, common_date=None, vxn=vxn, short_rate=short_rate_pct)
    maps = {sym: dict(zip(etfs[sym].dates, etfs[sym].total_return_closes())) for sym in quotes}
    common = sorted(set.intersection(*(set(m) for m in maps.values()))) if len(maps) == 3 else []
    r = short_rate_pct / 100.0
    if common:
        rel.common_date = common[-1]
        q = maps["QQQ"]
        if len(common) >= 2:
            d0, d1 = common[-2], common[-1]
            q_ret = q[d1] / q[d0] - 1
            if abs(q_ret) >= 0.002:
                for sym in ("QLD", "TQQQ"):
                    rel.day_multiple[sym] = (maps[sym][d1] / maps[sym][d0] - 1) / q_ret
        for key, n in (("20d", 20), ("1y", 252)):
            if len(common) > n:
                d0, d1 = common[-1 - n], common[-1]
                q_log = math.log(q[d1] / q[d0])
                target = rel.cost_20d if key == "20d" else rel.cost_1y
                for sym, lev in (("QLD", 2), ("TQQQ", 3)):
                    target[sym] = (math.log(maps[sym][d1] / maps[sym][d0]) - lev * q_log) * 100
        if "TQQQ" in rel.cost_20d:
            t = 20 / 252
            var = (-rel.cost_20d["TQQQ"] / 100 / t - 2 * r - EXPENSE_RATIO["TQQQ"]) / 3
            rel.implied_vol_20d = math.sqrt(var) * 100 if var > 0 else 0.0
    if "QQQ" in etfs:
        rel.hv20 = ind.realized_vol(etfs["QQQ"].closes, 20)
    if "TQQQ" in etfs and len(etfs["TQQQ"]) >= 200:
        sma200 = sum(etfs["TQQQ"].closes[-200:]) / 200
        rel.tqqq_disp = etfs["TQQQ"].last_close / sma200 * 100
    if vxn is not None:
        sigma = VXN_TO_REALIZED * vxn / 100
        rel.sigma = sigma * 100
        rel.drag = {"TQQQ": 3 * sigma ** 2 * 100, "QLD": sigma ** 2 * 100}
        rel.financing = {"TQQQ": 2 * r * 100, "QLD": r * 100}
        rel.kelly_3v2 = 2.5 * sigma ** 2 * 100
        rel.kelly_2v1 = 1.5 * sigma ** 2 * 100
    return rel


# ── 선택 기능: 보유 현황과 TQQQ 비중 상한 ────────────────────────────────────
@dataclass
class Holdings:
    shares: dict
    reserve_usd: float
    values: dict
    total: float
    tqqq_weight: float
    cap: Optional[float]

    @property
    def over_cap(self) -> bool:
        return self.cap is not None and self.tqqq_weight > self.cap


def compute_holdings(shares: dict, etfs: dict, reserve_usd: float = 0.0,
                     cap: Optional[float] = None, as_of: Optional[date] = None) -> Optional[Holdings]:
    """보유 수량(주)과 대기자금(달러)으로 TQQQ 평가 비중을 계산합니다. 보유 정보가 없으면 None.

    as_of 를 주면 그날(판정일) 종가로 평가합니다(문서: '판정일 종가 기준 TQQQ 평가액').
    """
    if not shares:
        return None

    def price(sym: str) -> float:
        s = etfs[sym]
        if as_of is None:
            return s.last_close
        older = [c for d, c in zip(s.dates, s.closes) if d <= as_of]
        return older[-1] if older else s.last_close

    values = {sym: shares.get(sym, 0.0) * price(sym) for sym in ETF_SYMBOLS if sym in etfs}
    total = sum(values.values()) + max(reserve_usd, 0.0)
    weight = values.get("TQQQ", 0.0) / total if total > 0 else 0.0
    return Holdings(dict(shares), reserve_usd, values, total, weight, cap)
