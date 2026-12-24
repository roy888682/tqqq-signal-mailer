"""테스트용 합성 데이터."""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone
from typing import Optional

from tqqq_signal import market_calendar as cal
from tqqq_signal.strategy import Bar


HARD_WORDS = ("이격도", "RSI", "VXN", "ON", "OFF", "m=", "배수", "감액", "대기자금", "판정", "투매", "적립", "변동성", "켈리",
              "레버리지", "추세", "휩쏘", "과열", "None", "nan")


def hard_words(text: str) -> list:
    """초등학생에게 어려운 말이나 프로그램 찌꺼기가 메일 문장에 섞였는지 찾습니다."""
    return [w for w in HARD_WORDS if w in text]


def trading_days(start: date, count: int) -> list:
    d = start if cal.is_trading_day(start) else cal.next_trading_day(start)
    out = []
    while len(out) < count:
        out.append(d)
        d = cal.next_trading_day(d)
    return out


def make_bars(specs: list, start: date = date(2024, 1, 8)) -> list:
    """지표값을 직접 지정한 Bar 목록. spec 키: disp, rsi_d, rsi_w, vxn, vxn_sma, close."""
    days = trading_days(start, len(specs))
    bars = []
    for d, s in zip(days, specs):
        close = s.get("close", 100.0)
        disp = s.get("disp", 110.0)
        vxn = s.get("vxn", 15.0)
        bars.append(Bar(d, close, close / disp * 100.0, disp, s.get("rsi_d", 50.0), s.get("rsi_w", 50.0), d,
                        vxn, d, s.get("vxn_sma", vxn), cal.last_trading_day_of_week(d) == d,
                        cal.last_trading_day_of_month(d) == d))
    return bars


def synthetic_prices(days: list) -> dict:
    """QQQ 경로와 그 2·3배 일일 수익률을 따르는 QLD·TQQQ, 그리고 VXN."""
    qqq, qld, tqqq, vxn = [], [], [], []
    for t, _ in enumerate(days):
        q = 300.0 * math.exp(0.0004 * t + 0.06 * math.sin(t / 23.0) + 0.02 * math.sin(t / 5.0))
        if t == 0:
            qld.append(50.0)
            tqqq.append(40.0)
        else:
            r = q / qqq[-1] - 1
            qld.append(qld[-1] * (1 + 2 * r))
            tqqq.append(tqqq[-1] * (1 + 3 * r))
        qqq.append(q)
        vxn.append(20.0 + 6.0 * math.sin(t / 17.0) + 2.0 * math.cos(t / 3.0))
    return {"QQQ": qqq, "QLD": qld, "TQQQ": tqqq, "VXN": vxn}


def yahoo_payload(days: list, closes: list, symbol: str) -> bytes:
    stamps = [int(datetime(d.year, d.month, d.day, 14, 30, tzinfo=timezone.utc).timestamp()) for d in days]
    data = {"chart": {"result": [{"meta": {"symbol": symbol}, "timestamp": stamps,
                                  "indicators": {"quote": [{"close": closes}], "adjclose": [{"adjclose": closes}]}}],
                      "error": None}}
    return json.dumps(data).encode()


def cboe_payload(days: list, closes: list) -> bytes:
    lines = ["DATE,OPEN,HIGH,LOW,CLOSE"]
    for d, c in zip(days, closes):
        lines.append(f"{d.month:02d}/{d.day:02d}/{d.year},{c:.2f},{c:.2f},{c:.2f},{c:.6f}")
    return ("\n".join(lines) + "\n").encode()


class FakeGetter:
    """Yahoo·Cboe 형식으로 합성 시세를 돌려주는 가짜 네트워크. fail 에 넣은 출처는 실패시킵니다."""

    def __init__(self, days: list, prices: dict, fail: Optional[set] = None, cboe_days: Optional[list] = None):
        self.days, self.prices, self.fail = days, prices, fail or set()
        self.cboe_days = cboe_days
        self.calls: list = []

    def __call__(self, url: str, headers=None, timeout=30.0, retries=2):
        from tqqq_signal.data_sources import DataError
        self.calls.append(url)
        if "cboe.com" in url:
            if "cboe" in self.fail:
                raise DataError("cboe down")
            n = len(self.cboe_days or self.days)
            return cboe_payload(self.days[:n], self.prices["VXN"][:n])
        if "finance.yahoo.com" in url:
            sym = url.split("/chart/")[1].split("?")[0].replace("%5E", "^")
            if f"yahoo:{sym}" in self.fail:
                raise DataError(f"yahoo {sym} down")
            key = "VXN" if sym == "^VXN" else sym
            return yahoo_payload(self.days, self.prices[key], sym)
        if "nasdaq.com" in url:
            sym = url.split("/quote/")[1].split("/")[0]
            if f"nasdaq:{sym}" in self.fail:
                raise DataError("nasdaq down")
            rows = [{"date": d.strftime("%m/%d/%Y"), "close": f"${c:,.2f}"}
                    for d, c in zip(reversed(self.days), reversed(self.prices[sym]))]
            return json.dumps({"data": {"tradesTable": {"rows": rows}}}).encode()
        raise DataError(f"unexpected url {url}")
