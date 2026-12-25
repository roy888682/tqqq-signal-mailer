"""시세 데이터 수집.

- ETF(QQQ·QLD·TQQQ) 일간 종가: Yahoo Finance 차트 API → (실패·지연 시) Nasdaq API
- VXN 일간 종가: Cboe 공식 CSV → (실패·지연 시) Yahoo Finance ^VXN → FRED VXNCLS

모두 API 키 없이 쓰는 공개 경로이며, 받은 데이터는 메모리에서만 처리합니다.
종가는 액면분할을 반영한 값(TradingView 기본 차트와 같은 기준)을 씁니다.
"""
from __future__ import annotations

import csv
import http.client
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
ETF_SYMBOLS = ("QQQ", "QLD", "TQQQ")

YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
NASDAQ_URL = "https://api.nasdaq.com/api/quote/{symbol}/historical?assetclass=etf&fromdate={start}&todate={end}&limit=9999"
NASDAQ_HEADERS = {"Accept": "application/json, text/plain, */*",
                  "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
CBOE_VXN_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VXN_History.csv"
FRED_VXN_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=VXNCLS"

Getter = Callable[..., bytes]
Logger = Callable[[str], None]


class DataError(RuntimeError):
    """시세를 받지 못했거나 형식이 예상과 다를 때."""


# ── 시계열 ─────────────────────────────────────────────────────────────────
@dataclass
class Series:
    symbol: str
    source: str
    dates: list
    closes: list
    adjusted: Optional[list] = None     # 배당까지 반영한 수정종가(있으면 수익률 계산에 사용)

    def __post_init__(self) -> None:
        if len(self.dates) != len(self.closes):
            raise DataError(f"{self.symbol}: 날짜와 종가 개수가 다릅니다.")
        if self.adjusted is not None and len(self.adjusted) != len(self.dates):
            raise DataError(f"{self.symbol}: 수정종가 개수가 다릅니다.")
        if any(b <= a for a, b in zip(self.dates, self.dates[1:])):
            raise DataError(f"{self.symbol}: 날짜가 오름차순이 아니거나 중복됩니다.")
        if any(not (c > 0) for c in self.closes):
            raise DataError(f"{self.symbol}: 0 이하이거나 숫자가 아닌 종가가 있습니다.")

    def __len__(self) -> int:
        return len(self.dates)

    @property
    def last_date(self) -> date:
        return self.dates[-1]

    @property
    def last_close(self) -> float:
        return self.closes[-1]

    def total_return_closes(self) -> list:
        return self.adjusted if self.adjusted is not None else self.closes

    def truncate(self, as_of: date) -> "Series":
        n = sum(1 for d in self.dates if d <= as_of)
        if n == 0:
            raise DataError(f"{self.symbol}: {as_of} 이전 데이터가 없습니다.")
        adj = self.adjusted[:n] if self.adjusted is not None else None
        return Series(self.symbol, self.source, self.dates[:n], self.closes[:n], adj)

    def since(self, start: date) -> "Series":
        """start 부터(그날 포함)의 값만 남깁니다."""
        i = bisect_left(self.dates, start)
        adj = self.adjusted[i:] if self.adjusted is not None else None
        return Series(self.symbol, self.source, self.dates[i:], self.closes[i:], adj)

    def as_map(self) -> dict:
        return dict(zip(self.dates, self.closes))


def _from_points(symbol: str, source: str, points: dict, adjusted: Optional[dict] = None) -> Series:
    """{날짜: 종가} → 정렬된 Series. 수정종가가 일부 빠졌으면 수정종가는 쓰지 않습니다."""
    if not points:
        raise DataError(f"{symbol}: {source} 응답에 종가가 없습니다.")
    dates = sorted(points)
    closes = [float(points[d]) for d in dates]
    adj = None
    if adjusted and all(d in adjusted for d in dates):
        adj = [float(adjusted[d]) for d in dates]
    return Series(symbol, source, dates, closes, adj)


# ── HTTP ───────────────────────────────────────────────────────────────────
def http_get(url: str, headers: Optional[dict] = None, timeout: float = 30.0,
             retries: int = 2, backoff: float = 3.0) -> bytes:
    """GET 요청. 429·5xx·네트워크 오류는 잠시 쉬었다가 다시 시도합니다."""
    hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    hdrs.update(headers or {})
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code not in (408, 429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException) as exc:
            last_exc = exc       # HTTPException: 응답 본문이 중간에 끊김(IncompleteRead) 등
        if attempt < retries:
            time.sleep(backoff * (attempt + 1))
    raise DataError(f"요청 실패: {urllib.parse.urlsplit(url).netloc} ({type(last_exc).__name__}: {last_exc})")


# ── 파서(네트워크 없이 시험 가능) ───────────────────────────────────────────
def parse_yahoo_chart(payload: bytes, symbol: str) -> Series:
    try:
        data = json.loads(payload)
        chart = data["chart"]
        if chart.get("error"):
            raise DataError(f"{symbol}: Yahoo 오류 {chart['error']}")
        result = chart["result"][0]
        stamps = result.get("timestamp") or []
        quote = result["indicators"]["quote"][0]
        closes = quote.get("close") or []
        adj_block = (result["indicators"].get("adjclose") or [{}])[0]
        adjcloses = adj_block.get("adjclose") if adj_block else None
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise DataError(f"{symbol}: Yahoo 응답 형식이 예상과 다릅니다 ({exc}).") from exc
    points, adj = {}, {}
    for i, ts in enumerate(stamps):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        # 일봉 타임스탬프는 미국 정규장 개장(09:30 ET = 13:30/14:30 UTC)이라 UTC 날짜가 거래일과 같습니다.
        d = datetime.fromtimestamp(int(ts), timezone.utc).date()
        points[d] = c                      # 같은 날짜가 두 번 오면 나중 값(최신)을 씁니다.
        if adjcloses and i < len(adjcloses) and adjcloses[i] is not None:
            adj[d] = adjcloses[i]
    return _from_points(symbol, "Yahoo Finance", points, adj or None)


def _num(text: str) -> float:
    return float(str(text).replace("$", "").replace(",", "").strip())


def parse_nasdaq_history(payload: bytes, symbol: str) -> Series:
    try:
        data = json.loads(payload)
        rows = ((data.get("data") or {}).get("tradesTable") or {}).get("rows") or []
    except (ValueError, AttributeError) as exc:
        raise DataError(f"{symbol}: Nasdaq 응답 형식이 예상과 다릅니다 ({exc}).") from exc
    points = {}
    for row in rows:
        try:
            d = datetime.strptime(row["date"], "%m/%d/%Y").date()
            points[d] = _num(row["close"])
        except (KeyError, ValueError):
            continue
    return _from_points(symbol, "Nasdaq", points)


def parse_cboe_csv(payload: bytes, symbol: str = "VXN") -> Series:
    text = payload.decode("utf-8-sig", "replace")
    reader = csv.DictReader(io.StringIO(text))
    points = {}
    for row in reader:
        try:
            d = datetime.strptime(row["DATE"].strip(), "%m/%d/%Y").date()
            points[d] = float(row["CLOSE"])
        except (KeyError, ValueError, AttributeError):
            continue
    return _from_points(symbol, "Cboe", points)


def parse_fred_csv(payload: bytes, symbol: str = "VXN") -> Series:
    text = payload.decode("utf-8-sig", "replace")
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header or len(header) < 2:
        raise DataError(f"{symbol}: FRED 응답 형식이 예상과 다릅니다.")
    points = {}
    for row in reader:
        if len(row) < 2 or row[1].strip() in ("", "."):
            continue
        try:
            points[date.fromisoformat(row[0].strip())] = float(row[1])
        except ValueError:
            continue
    return _from_points(symbol, "FRED", points)


# ── 수집 ───────────────────────────────────────────────────────────────────
def fetch_yahoo(symbol: str, start: date, end: date, getter: Getter = http_get) -> Series:
    p1 = int(datetime.combine(start, datetime.min.time(), timezone.utc).timestamp())
    p2 = int(datetime.combine(end + timedelta(days=2), datetime.min.time(), timezone.utc).timestamp())
    query = urllib.parse.urlencode({"period1": p1, "period2": p2, "interval": "1d",
                                    "includeAdjustedClose": "true", "events": "split"})
    errors = []
    for host in YAHOO_HOSTS:
        url = f"https://{host}/v8/finance/chart/{urllib.parse.quote(symbol)}?{query}"
        try:
            return parse_yahoo_chart(getter(url, headers={"Accept": "application/json"}), symbol)
        except DataError as exc:
            errors.append(str(exc))
    raise DataError("; ".join(errors))


def fetch_nasdaq(symbol: str, start: date, end: date, getter: Getter = http_get) -> Series:
    start = max(start, end - timedelta(days=3653))          # 예비 출처에는 최근 10년만 요청합니다.
    url = NASDAQ_URL.format(symbol=symbol, start=start.isoformat(), end=end.isoformat())
    return parse_nasdaq_history(getter(url, headers=NASDAQ_HEADERS), symbol)


def fetch_cboe_vxn(getter: Getter = http_get) -> Series:
    return parse_cboe_csv(getter(CBOE_VXN_URL))


def fetch_fred_vxn(getter: Getter = http_get) -> Series:
    return parse_fred_csv(getter(FRED_VXN_URL, timeout=45.0, retries=1))


def merge_newer(base: Series, extra: Series, tolerance: float = 0.02) -> tuple:
    """base 뒤에 extra의 더 최신 날짜만 이어 붙입니다.

    두 출처의 기준(액면분할 반영 등)이 다르면 잘못 이어질 수 있으므로,
    겹치는 마지막 날의 종가 차이가 tolerance(2%)를 넘으면 붙이지 않습니다.
    반환: (Series, 붙인 날짜 수)
    """
    newer = [i for i, d in enumerate(extra.dates) if d > base.last_date]
    if not newer:
        return base, 0
    common = sorted(set(base.dates) & set(extra.dates))
    if common:
        d = common[-1]
        a, b = base.as_map()[d], extra.as_map()[d]
        if abs(a - b) / a > tolerance:
            return base, 0
    elif extra.dates[newer[0]] - base.last_date > timedelta(days=7):
        return base, 0
    dates = base.dates + [extra.dates[i] for i in newer]
    closes = base.closes + [extra.closes[i] for i in newer]
    adj = None
    if base.adjusted is not None:
        # 새로 붙인 날은 배당 정보가 없으므로 종가 변화율로 수정종가를 이어 갑니다.
        adj = list(base.adjusted)
        for i in newer:
            prev_close = closes[len(adj) - 1]
            adj.append(adj[-1] * extra.closes[i] / prev_close)
    merged = Series(base.symbol, f"{base.source}+{extra.source}", dates, closes, adj)
    return merged, len(newer)


@dataclass
class MarketData:
    etfs: dict
    vxn: Series
    notes: list = field(default_factory=list)


def _log_none(_: str) -> None:
    return None


def load_market_data(start: date, end: date, expected: Optional[date] = None,
                     getter: Getter = http_get, log: Logger = _log_none) -> MarketData:
    """세 ETF와 VXN 종가를 모읍니다. 1순위 출처가 실패하거나 expected 거래일이 빠져 있으면 예비 출처를 씁니다."""
    notes: list = []
    etfs: dict = {}
    for sym in ETF_SYMBOLS:
        series: Optional[Series] = None
        try:
            series = fetch_yahoo(sym, start, end, getter)
        except DataError as exc:
            notes.append(f"{sym}: Yahoo 실패 → Nasdaq 사용 ({exc})")
            log(notes[-1])
        if series is None or (expected and series.last_date < expected):
            try:
                alt = fetch_nasdaq(sym, start, end, getter)
                if series is None:
                    series = alt
                else:
                    series, added = merge_newer(series, alt)
                    if added:
                        notes.append(f"{sym}: Yahoo 최신 종가 지연 → Nasdaq 최신 {added}일 보충")
                        log(notes[-1])
            except DataError as exc:
                if series is None:
                    raise DataError(f"{sym} 종가를 어느 출처에서도 받지 못했습니다: {exc}") from exc
                notes.append(f"{sym}: Nasdaq 보충 실패 ({exc})")
                log(notes[-1])
        etfs[sym] = series
        log(f"{sym}: {series.source} {len(series)}일 ({series.dates[0]} ~ {series.last_date})")

    vxn: Optional[Series] = None
    try:
        vxn = fetch_cboe_vxn(getter)
    except DataError as exc:
        notes.append(f"VXN: Cboe 실패 → Yahoo ^VXN 사용 ({exc})")
        log(notes[-1])
    if vxn is None or (expected and vxn.last_date < expected):
        try:
            alt = fetch_yahoo("^VXN", start, end, getter)
            alt = Series("VXN", alt.source, alt.dates, alt.closes)
            if vxn is None:
                vxn = alt
            else:
                vxn, added = merge_newer(vxn, alt)
                if added:
                    notes.append(f"VXN: Cboe 최신 종가 지연 → Yahoo 최신 {added}일 보충")
                    log(notes[-1])
        except DataError as exc:
            notes.append(f"VXN: Yahoo 실패 ({exc})")
            log(notes[-1])
    if vxn is None:
        try:
            vxn = fetch_fred_vxn(getter)
            notes.append("VXN: FRED VXNCLS 사용(하루 늦게 갱신될 수 있음)")
            log(notes[-1])
        except DataError as exc:
            raise DataError(f"VXN 종가를 어느 출처에서도 받지 못했습니다: {exc}") from exc
    log(f"VXN: {vxn.source} {len(vxn)}일 ({vxn.dates[0]} ~ {vxn.last_date})")
    return MarketData(etfs, vxn, notes)
