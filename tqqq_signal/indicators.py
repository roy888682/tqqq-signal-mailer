"""보조지표 계산(표준 라이브러리만 사용).

- 단순이동평균(SMA)
- RSI(14): Wilder 평활 방식(TradingView ta.rsi 와 같은 방식)
- 기간 중앙값, 실현변동성, 로그수익률
"""
from __future__ import annotations

import math
from statistics import median, pstdev
from typing import Optional, Sequence


def sma(values: Sequence[float], n: int) -> list:
    """n기간 단순이동평균. 앞쪽 n-1개는 None."""
    out: list = [None] * len(values)
    if n <= 0:
        raise ValueError("n must be positive")
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def wilder_rsi(values: Sequence[float], n: int = 14) -> list:
    """Wilder 방식 RSI.

    첫 값은 처음 n개 변화폭의 단순평균으로 시작하고, 이후에는
    평균 = (직전 평균 × (n-1) + 이번 값) ÷ n 으로 평활합니다.
    앞쪽 n개(변화폭이 n개 모이기 전)는 None.
    """
    out: list = [None] * len(values)
    if len(values) <= n:
        return out
    gain = loss = 0.0
    for i in range(1, n + 1):
        ch = values[i] - values[i - 1]
        gain += max(ch, 0.0)
        loss += max(-ch, 0.0)
    avg_gain, avg_loss = gain / n, loss / n
    out[n] = _rsi_value(avg_gain, avg_loss)
    for i in range(n + 1, len(values)):
        ch = values[i] - values[i - 1]
        avg_gain = (avg_gain * (n - 1) + max(ch, 0.0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-ch, 0.0)) / n
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def window_median(values: Sequence[Optional[float]], start: int, end: int) -> tuple:
    """values[start:end] 중 None 이 아닌 값의 중앙값과 개수."""
    window = [v for v in values[max(0, start):end] if v is not None]
    if not window:
        return None, 0
    return median(window), len(window)


def log_return(a: float, b: float) -> float:
    return math.log(b / a)


def pct_change(a: float, b: float) -> float:
    return (b / a - 1.0) * 100.0


def rolling_vol(closes: Sequence[float], n: int) -> list:
    """날마다 최근 n개 일간 로그수익률의 연율화 표준편차(%). 앞쪽 n개는 None. 마지막 값은 realized_vol 과 같습니다."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    out: list = [None] * len(closes)
    for i in range(n, len(closes)):
        window = rets[i - n:i]
        mean = sum(window) / n
        out[i] = math.sqrt(sum((r - mean) ** 2 for r in window) / n * 252) * 100.0
    return out


def realized_vol(closes: Sequence[float], n: int) -> Optional[float]:
    """최근 n개 일간 로그수익률의 연율화 표준편차(%). 데이터가 모자라면 None."""
    if len(closes) < n + 1:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - n, len(closes))]
    return pstdev(rets) * math.sqrt(252) * 100.0
