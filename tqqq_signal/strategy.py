"""결합 규칙 엔진: 200일 이격도·RSI(14)·VXN으로 TQQQ 배수와 감액분 행선지를 정하고 세 ETF 중 하나를 고릅니다.

docs/strategy.md(「QQQ·QLD·TQQQ 적립식 투자를 위한 TQQQ 매수 타이밍 보조지표 3선」)의 규칙을 옮겼습니다.
과거 시세를 처음부터 다시 재생(replay)해 ON·OFF 상태, 투매 확인 경계·발동·분할 일정, 회복 확인 집행을
계산하므로 실행 사이에 상태 파일이 필요 없습니다. 같은 데이터면 어디서 실행해도 같은 결과가 나옵니다.

용어
- B: 매 적립일의 TQQQ 기준 매수액(이 프로그램에서는 '이번 적립금' 전체)
- m: 세 지표가 각각 정한 TQQQ 배수 중 가장 낮은 값 → m×B 만 TQQQ, (1−m)×B 는 감액분 행선지
- 대기자금: TQQQ를 사지 않을 때 모아 두는 현금성 자산(MMF·단기채 등)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from . import indicators as ind
from . import market_calendar as cal
from .data_sources import Series

RESERVE = "대기자금"
ETFS = ("QQQ", "QLD", "TQQQ")
LEVERAGE = {"QQQ": 1, "QLD": 2, "TQQQ": 3}
PRIORITY = {RESERVE: 0, "QQQ": 1, "QLD": 2}      # 동률이면 대기자금 → QQQ → QLD 순
ON, OFF = "ON", "OFF"
DAILY, WEEKLY, MONTHLY = "daily", "weekly", "monthly"
FREQUENCIES = (DAILY, WEEKLY, MONTHLY)
FREQ_LABEL = {DAILY: "매일(거래일 종가마다 판정)", WEEKLY: "매주(주 마지막 거래일 종가에 판정)",
              MONTHLY: "매월(월 마지막 거래일 종가에 판정)"}

PENDING, SIGNALED, CANCELED = "대기", "신호", "취소"


@dataclass(frozen=True)
class RuleParams:
    """보조지표 3선 문서의 기준값. 바꾸면 규칙 전체가 그 값으로 다시 계산됩니다."""
    sma_len: int = 200
    rsi_len: int = 14
    exit_below: float = 97.0          # ON→OFF: 이격도 97 미만
    entry_at: float = 103.0           # OFF→ON: 이격도 103 이상 + (주봉 RSI 60 이상 또는 연속 판정)
    overheat: float = 115.0           # 이격도 115 이상: 0.5배(감액분 QQQ)
    extreme_overheat: float = 125.0   # 이격도 125 이상: 0.25배(감액분 QQQ)
    weekly_rsi_confirm: float = 60.0
    streak_weeks: int = 8             # 이격도 103 이상 연속 8주 판정 → 주봉 RSI 무관 ON
    streak_months: int = 2            # 월 적립은 연속 2회
    rsi_floor: float = 30.0           # 일봉 RSI 30 미만: 투매 진행 중 → TQQQ 매수 보류
    rsi_pullback_high: float = 45.0   # 30–45: 눌림일 집행(주·월 적립)
    rsi_overheat: float = 75.0        # 일봉 또는 주봉 75 이상: 0.5배(QQQ)
    rsi_extreme: float = 80.0         # 일봉 80 이상: 0.25배(QQQ)
    vxn_full: float = 18.0            # VXN 18 미만: 1.0배
    vxn_half: float = 21.0            # 18–21: 0.5배(QLD)
    vxn_qld: float = 25.0             # 21–25: 0(QLD) / 25 이상: 0(QQQ, OFF면 대기자금)
    vxn_arm: float = 40.0             # 투매 확인: 경계 진입
    vxn_disarm: float = 25.0          # 경계 해제
    vxn_trigger_ratio: float = 0.8    # 발동: 경계 진입 후 최고 종가의 0.8배 이하
    vxn_sma_len: int = 10             #       그리고 VXN 10일 이동평균 아래로 마감
    spike_lookback: int = 252         # 급등 배율 분모: 경계 진입 직전 252거래일 VXN 중앙값
    spike_tqqq: float = 2.0           # 급등 배율 2.0 이상 → TQQQ
    spike_qqq: float = 1.5            # 1.5–2.0 → QQQ, 1.5 미만 → 투입하지 않음
    tranche_gap_days: int = 28        # 2·3차: 직전 회차로부터 4주가 지난 뒤 첫 적립일
    divergence_lookback: int = 40     # 상승 다이버전스: 최근 40거래일 안의 종가 저점
    divergence_rsi_gap: float = 5.0   #   그날 일봉 RSI가 저점 날보다 5포인트 이상 높음
    recovery_steps: int = 3           # 회복 확인: 대기자금 1/3 → 남은 금액 1/2 → 남은 전액


# ── 일별 지표 ──────────────────────────────────────────────────────────────
@dataclass
class Bar:
    d: date
    close: float
    sma: Optional[float]
    disp: Optional[float]             # 이격도 = 종가 ÷ 200일 SMA × 100
    rsi_d: Optional[float]            # 일봉 RSI(14)
    rsi_w: Optional[float]            # 주봉 RSI(14): 그날까지 마감된 주 기준
    rsi_w_date: Optional[date]        # 주봉 RSI가 가리키는 주의 마지막 거래일
    vxn: Optional[float]
    vxn_date: Optional[date]          # 실제로 쓴 VXN 종가의 날짜(같은 날이 없으면 직전 값)
    vxn_sma: Optional[float]          # VXN 10일 이동평균
    week_end: bool                    # 그 주의 마지막 거래일인가
    month_end: bool                   # 그 달의 마지막 거래일인가


def build_bars(qqq: Series, vxn: Series, params: RuleParams = RuleParams()) -> list:
    """QQQ 거래일마다 이격도·일봉/주봉 RSI·VXN(10일선)을 계산합니다."""
    dates, closes = qqq.dates, qqq.closes
    n = len(dates)
    sma_vals = ind.sma(closes, params.sma_len)
    rsi_d = ind.wilder_rsi(closes, params.rsi_len)

    week_end, month_end = [False] * n, [False] * n
    for i, d in enumerate(dates):
        if i < n - 1:
            nxt = dates[i + 1]
            week_end[i] = d.isocalendar()[:2] != nxt.isocalendar()[:2]
            month_end[i] = (d.year, d.month) != (nxt.year, nxt.month)
        else:   # 마지막 날은 NYSE 달력으로 그 주·그 달의 마지막 거래일인지 판단
            week_end[i] = cal.last_trading_day_of_week(d) == d
            month_end[i] = cal.last_trading_day_of_month(d) == d

    wk_idx = [i for i in range(n) if week_end[i]]
    wk_rsi = ind.wilder_rsi([closes[i] for i in wk_idx], params.rsi_len)
    rsi_w: list = [None] * n
    rsi_w_date: list = [None] * n
    j = -1
    for i in range(n):
        while j + 1 < len(wk_idx) and wk_idx[j + 1] <= i:
            j += 1
        if j >= 0:
            rsi_w[i], rsi_w_date[i] = wk_rsi[j], dates[wk_idx[j]]

    aligned: list = [None] * n
    aligned_date: list = [None] * n
    k = -1
    for i, d in enumerate(dates):
        while k + 1 < len(vxn.dates) and vxn.dates[k + 1] <= d:
            k += 1
        if k >= 0:
            aligned[i], aligned_date[i] = vxn.closes[k], vxn.dates[k]
    vxn_sma: list = [None] * n
    first = next((i for i in range(n) if aligned[i] is not None), None)
    if first is not None:
        for off, v in enumerate(ind.sma(aligned[first:], params.vxn_sma_len)):
            vxn_sma[first + off] = v

    bars = []
    for i, d in enumerate(dates):
        disp = closes[i] / sma_vals[i] * 100.0 if sma_vals[i] else None
        bars.append(Bar(d, closes[i], sma_vals[i], disp, rsi_d[i], rsi_w[i], rsi_w_date[i],
                        aligned[i], aligned_date[i], vxn_sma[i], week_end[i], month_end[i]))
    return bars


# ── 지표별 판정과 결합 ─────────────────────────────────────────────────────
@dataclass
class Verdict:
    key: str              # disparity | rsi | vxn
    name: str             # 표시 이름
    mult: float           # 이 지표가 정한 TQQQ 배수
    dest: Optional[str]   # 감액분 행선지
    zone: str             # 해당 구간
    reason: str           # 판단 근거(한 문장)


def rsi_zone(rsi: float, p: RuleParams = RuleParams()) -> str:
    if rsi < p.rsi_floor:
        return "투매 진행(30 미만)"
    if rsi <= p.rsi_pullback_high:
        return "눌림(30–45)"
    if rsi < p.rsi_overheat:
        return "중립(45–75)"
    if rsi < p.rsi_extreme:
        return "과열(75–80)"
    return "극과열(80 이상)"


def disparity_verdict(bar: Bar, state: str, p: RuleParams) -> Verdict:
    d = bar.disp
    name = "① 200일 이격도"
    if state == OFF:
        return Verdict("disparity", name, 0.0, RESERVE, "추세 이탈(OFF)",
                       f"OFF 국면(이격도 {d:.1f})이라 TQQQ 신규 매수를 멈추고 몫을 대기자금으로 돌립니다.")
    if d < p.exit_below:
        return Verdict("disparity", name, 0.0, RESERVE, f"이탈 경고({p.exit_below:g} 미만)",
                       f"이격도 {d:.1f}로 {p.exit_below:g} 아래지만 판정일이 아니라 아직 ON입니다. 다음 판정일에 이 값이면 OFF로 바뀝니다.")
    if d >= p.extreme_overheat:
        return Verdict("disparity", name, 0.25, "QQQ", f"극과열({p.extreme_overheat:g} 이상)",
                       f"이격도 {d:.1f}: 200일선 위로 크게 벌어져 되돌림 위험이 커서 TQQQ를 0.25배로 줄입니다.")
    if d >= p.overheat:
        return Verdict("disparity", name, 0.5, "QQQ", f"과열({p.overheat:g}–{p.extreme_overheat:g})",
                       f"이격도 {d:.1f}: 과열 구간이라 TQQQ를 0.5배로 줄이고 감액분은 QQQ로 보냅니다.")
    if d >= p.entry_at:
        return Verdict("disparity", name, 1.0, None, f"정상 상승({p.entry_at:g}–{p.overheat:g})",
                       f"이격도 {d:.1f}: 상승 추세가 과열 없이 이어지는 레버리지 우호 구간입니다.")
    return Verdict("disparity", name, 0.5, "QLD", f"휩쏘 구간({p.exit_below:g}–{p.entry_at:g})",
                   f"이격도 {d:.1f}: 200일선 근처라 신호가 자주 뒤집히는 구간이어서 TQQQ를 0.5배로 줄이고 감액분은 QLD로 보냅니다.")


def rsi_verdict(bar: Bar, state: str, p: RuleParams) -> Verdict:
    rd, rw = bar.rsi_d, bar.rsi_w
    name = "② RSI(14)"
    zone = rsi_zone(rd, p)
    if state == OFF:
        return Verdict("rsi", name, 1.0, None, zone,
                       "OFF 국면에서는 과열 감속을 쓰지 않습니다(이격도가 이미 0배). 일봉 30 미만이면 투매 확인 분할분 집행을 미룹니다.")
    if rd >= p.rsi_extreme:
        return Verdict("rsi", name, 0.25, "QQQ", "극과열(일봉 80 이상)",
                       f"일봉 RSI {rd:.1f}: 단기 극과열이라 TQQQ를 0.25배로 줄입니다.")
    if rd >= p.rsi_overheat or rw >= p.rsi_overheat:
        which = "일봉" if rd >= p.rsi_overheat else "주봉"
        val = rd if rd >= p.rsi_overheat else rw
        return Verdict("rsi", name, 0.5, "QQQ", f"과열({which} 75 이상)",
                       f"{which} RSI {val:.1f}: 과열이라 TQQQ를 0.5배로 줄이고 감액분은 QQQ로 보냅니다(매도 신호는 아님).")
    if rd < p.rsi_floor:
        return Verdict("rsi", name, 1.0, None, zone,
                       f"일봉 RSI {rd:.1f}: 투매가 진행 중이라 배수와 별개로 TQQQ 매수를 보류합니다"
                       "(매일 적립은 그날 TQQQ 몫을 대기자금으로, 주·월 적립은 주기 안에서 30 이상 마감을 기다림).")
    return Verdict("rsi", name, 1.0, None, zone,
                   f"일봉 RSI {rd:.1f}·주봉 RSI {rw:.1f}: 과열이 아니어서 배수를 줄이지 않습니다.")


def vxn_verdict(bar: Bar, p: RuleParams) -> Verdict:
    v = bar.vxn
    name = "③ VXN"
    if v < p.vxn_full:
        return Verdict("vxn", name, 1.0, None, f"저변동({p.vxn_full:g} 미만)",
                       f"VXN {v:.2f}: 3배가 2배보다 유리한 저변동 구간입니다(안전 구간은 아님).")
    if v < p.vxn_half:
        return Verdict("vxn", name, 0.5, "QLD", f"변동성 경계({p.vxn_full:g}–{p.vxn_half:g})",
                       f"VXN {v:.2f}: 3배와 2배의 우열이 가정에 따라 바뀌는 구간이라 TQQQ와 QLD에 반씩 나눕니다.")
    if v < p.vxn_qld:
        return Verdict("vxn", name, 0.0, "QLD", f"변동성 보통({p.vxn_half:g}–{p.vxn_qld:g})",
                       f"VXN {v:.2f}: 변동성 비용 때문에 2배(QLD)가 3배보다 유리한 구간입니다.")
    return Verdict("vxn", name, 0.0, "QQQ", f"고변동({p.vxn_qld:g} 이상)",
                   f"VXN {v:.2f}: 향후 1개월 변동성 비용 기준으로 1배(QQQ)가 유리한 고변동 구간입니다.")


def combine(verdicts: list) -> tuple:
    """가장 낮은 배수 m과 감액분 행선지(동률이면 대기자금 → QQQ → QLD), 그 배수를 준 지표들."""
    m = min(v.mult for v in verdicts)
    if m >= 1.0:
        return 1.0, None, []
    setters = [v for v in verdicts if v.mult == m]
    dest = min((v.dest for v in setters if v.dest), key=lambda x: PRIORITY[x])
    return m, dest, [v.name for v in setters]


def weights(m: float, dest: Optional[str], tqqq_to: str = "TQQQ") -> dict:
    """기준액 B 대비 비중. tqqq_to 로 TQQQ 몫의 실제 행선지(대기자금·QQQ 등)를 바꿀 수 있습니다."""
    w = {"TQQQ": 0.0, "QLD": 0.0, "QQQ": 0.0, RESERVE: 0.0}
    if dest and m < 1.0:
        w[dest] += 1.0 - m
    if m > 0:
        w[tqqq_to] += m
    return w


def pick_from_weights(w: dict) -> tuple:
    """비중이 가장 큰 ETF(동률이면 레버리지가 낮은 쪽). ETF 비중이 모두 0이면 (QQQ, True: 매수 보류)."""
    best = max(ETFS, key=lambda e: (round(w.get(e, 0.0), 9), -LEVERAGE[e]))
    if w.get(best, 0.0) <= 0:
        return "QQQ", True
    return best, False


# ── 엔진 상태 ──────────────────────────────────────────────────────────────
@dataclass
class Event:
    d: date
    kind: str
    text: str


@dataclass
class ArmState:
    arm_date: date
    median: Optional[float]
    median_n: int
    post_max: float
    post_max_date: date
    consumed: bool = False            # 이번 경계 상태에서 이미 발동했는가(새 최고치가 나오면 다시 False)


@dataclass
class Tranche:
    n: int
    status: str = PENDING
    due_date: Optional[date] = None   # 집행 조건(일정)이 처음 충족된 날
    signal_date: Optional[date] = None  # 신호가 난 날(다음 거래일 시가 집행)
    advanced: bool = False            # 상승 다이버전스로 앞당겨졌는가
    deferred_rsi: bool = False        # RSI 30 미만으로 미뤄진 적이 있는가


@dataclass
class Trigger:
    d: date
    arm_date: date
    post_max: float
    median: Optional[float]
    ratio: Optional[float]
    target: Optional[str]             # TQQQ | QQQ | None(투입 안 함)
    tranches: list = field(default_factory=list)
    canceled: Optional[date] = None
    cancel_reason: str = ""

    @property
    def active(self) -> bool:
        return self.canceled is None and any(t.status == PENDING for t in self.tranches)


@dataclass
class Recovery:
    start: date
    steps_done: int = 0
    last_step: Optional[date] = None
    stopped: Optional[date] = None
    step_dates: list = field(default_factory=list)

    def finished(self, total: int) -> bool:
        return self.steps_done >= total


@dataclass
class Allocation:
    d: date
    state: str
    verdicts: list
    m: float
    dest: Optional[str]
    binding: list


@dataclass
class Period:
    judge_date: date
    alloc: Allocation
    tqqq_status: str = "없음"           # 없음 | 매수 | 대기 | 눌림일 신호 | 주기 말 매수 | 대기자금 이전
    tqqq_signal_date: Optional[date] = None


@dataclass
class Action:
    kind: str                         # 정기 적립 | 투매 확인 n차 | 회복 확인 n차
    source: str                       # 적립액 B | 대기자금
    fraction: float                   # source 대비 비율
    split: dict                       # 이 집행 금액을 나누는 비중(TQQQ/QLD/QQQ/대기자금)
    note: str = ""


@dataclass
class Snapshot:
    d: date
    state: str
    disp: float
    rsi_d: float
    rsi_w: float
    vxn: float
    m: float
    dest: Optional[str]
    pick: str
    hold: bool
    tags: list


@dataclass
class EngineResult:
    params: RuleParams
    frequency: str
    bars: list
    start: int
    bar: Bar                          # 마지막 거래일
    state: str
    state_since: date
    streak: int
    streak_needed: int
    judgment_today: bool
    period: Period                    # 지금 적용 중인 판정(주·월 적립이면 마지막 판정일 기준)
    today: Allocation                 # 오늘 종가로 새로 계산한 판정(참고용)
    arm: Optional[ArmState]
    trigger: Optional[Trigger]
    recovery: Optional[Recovery]
    recovery_step_today: Optional[tuple]
    divergence_today: Optional[dict]
    tranche_today: Optional[Tranche]
    actions: list
    pick: str
    pick_hold: bool                   # True면 규칙상 매수 보류(대기자금 적립), 선정 ETF는 상대적 차선
    pick_basis: str
    events: list
    snapshots: list
    recovery_min_days: int
    tranche_cap_b: float              # 투매 확인 회당 상한(적립액 B의 몇 배)


def _first_ready(bars: list) -> Optional[int]:
    for i, b in enumerate(bars):
        if None not in (b.disp, b.rsi_d, b.rsi_w, b.vxn, b.vxn_sma):
            return i
    return None


def run_engine(bars: list, params: RuleParams = RuleParams(), frequency: str = DAILY,
               recovery_min_days: Optional[int] = None, tranche_cap_b: Optional[float] = None) -> EngineResult:
    """시세를 처음부터 재생해 마지막 거래일의 판정과 집행 항목을 계산합니다."""
    if frequency not in FREQUENCIES:
        raise ValueError(f"frequency 는 {FREQUENCIES} 중 하나여야 합니다: {frequency!r}")
    if recovery_min_days is None:
        # 매일 적립이면 '3회 적립일'이 3거래일로 몰리지 않도록 회차 사이를 최소 7일 띄웁니다.
        recovery_min_days = 7 if frequency == DAILY else 0
    if tranche_cap_b is None:
        # 문서의 회당 상한 3B는 주·월 적립 기준. 매일 적립이면 3주치 적립액(15B)을 상한으로 씁니다.
        tranche_cap_b = 15.0 if frequency == DAILY else 3.0
    p = params
    need_streak = p.streak_months if frequency == MONTHLY else p.streak_weeks
    start = _first_ready(bars)
    if start is None:
        raise ValueError("지표를 계산할 데이터가 부족합니다(QQQ 200거래일·주봉 15주·VXN 10일 이상 필요).")

    def is_judgment(b: Bar) -> bool:
        return True if frequency == DAILY else (b.week_end if frequency == WEEKLY else b.month_end)

    def is_checkpoint(b: Bar) -> bool:
        return b.month_end if frequency == MONTHLY else b.week_end

    vxn_vals = [b.vxn for b in bars]
    first = bars[start]
    state = ON if first.disp >= p.entry_at else OFF
    state_since = first.d
    streak = 0
    arm: Optional[ArmState] = None
    trigger: Optional[Trigger] = None
    recovery: Optional[Recovery] = None
    period: Optional[Period] = None
    events: list = [Event(first.d, "시작", f"계산 시작: 이격도 {first.disp:.1f} → 처음 상태 {state}")]
    snapshots: list = []
    today_alloc: Optional[Allocation] = None
    recovery_step_today = divergence_today = tranche_today = None
    closed_today: Optional[Period] = None
    judge = False

    for i in range(start, len(bars)):
        b = bars[i]
        tags: list = []
        recovery_step_today = divergence_today = tranche_today = closed_today = None
        judge = is_judgment(b)

        # 1) ON·OFF 판정(판정일에만). 연속 판정 횟수는 주(월) 마지막 거래일마다 셉니다.
        if is_checkpoint(b):
            streak = streak + 1 if b.disp >= p.entry_at else 0
        if judge:
            if state == ON and b.disp < p.exit_below:
                state, state_since, streak = OFF, b.d, 0
                events.append(Event(b.d, "ON→OFF", f"이격도 {b.disp:.1f} < {p.exit_below:g}: 추세 이탈(OFF), TQQQ 신규 매수 중단"))
                tags.append("ON→OFF")
                if recovery and not recovery.finished(p.recovery_steps) and recovery.stopped is None:
                    recovery.stopped = b.d
                    events.append(Event(b.d, "회복 집행 중단", "다시 OFF가 되어 남은 회복 확인 회차를 멈춤"))
            elif state == OFF and b.disp >= p.entry_at and (b.rsi_w >= p.weekly_rsi_confirm or streak >= need_streak):
                why = (f"주봉 RSI {b.rsi_w:.1f} ≥ {p.weekly_rsi_confirm:g}" if b.rsi_w >= p.weekly_rsi_confirm
                       else f"이격도 {p.entry_at:g} 이상 연속 {streak}회 판정")
                state, state_since = ON, b.d
                events.append(Event(b.d, "OFF→ON", f"이격도 {b.disp:.1f} ≥ {p.entry_at:g}, {why}: 회복 확인(ON)"))
                tags.append("OFF→ON")
                if trigger and trigger.active:
                    for t in trigger.tranches:
                        if t.status == PENDING:
                            t.status = CANCELED
                    trigger.canceled, trigger.cancel_reason = b.d, "회복 확인(OFF→ON)으로 남은 회차 취소"
                    events.append(Event(b.d, "분할 취소", "회복 확인으로 미집행 투매 확인 분할분을 취소하고 대기자금에 합침"))
                recovery = Recovery(start=b.d)

        # 2) 투매 확인: VXN 일간 종가로 경계 진입·발동·취소·해제
        v = b.vxn
        if arm is None:
            if v >= p.vxn_arm:
                med, cnt = ind.window_median(vxn_vals, i - p.spike_lookback, i)
                arm = ArmState(b.d, med, cnt, v, b.d)
                events.append(Event(b.d, "경계 진입", f"VXN {v:.2f} ≥ {p.vxn_arm:g}: 투매 확인 경계 진입"
                                    + (f"(직전 {cnt}거래일 중앙값 {med:.2f})" if med else "")))
                tags.append("경계 진입")
        else:
            if v > arm.post_max:
                arm.post_max, arm.post_max_date = v, b.d
                if trigger and trigger.arm_date == arm.arm_date:
                    if trigger.active:
                        for t in trigger.tranches:
                            if t.status == PENDING:
                                t.status = CANCELED
                        trigger.canceled, trigger.cancel_reason = b.d, f"VXN 새 최고치 {v:.2f}로 발동 취소"
                        events.append(Event(b.d, "발동 취소", f"VXN {v:.2f}가 경계 진입 후 최고치를 넘어 발동 취소, 경계 상태로 복귀"))
                        tags.append("발동 취소")
                    # 이미 끝났거나 회복 확인으로 취소된 발동이어도, 새 최고치가 나오면 경계 상태로 돌아가 다시 발동할 수 있습니다.
                    arm.consumed = False
            if v < p.vxn_disarm:
                events.append(Event(b.d, "경계 해제", f"VXN {v:.2f} < {p.vxn_disarm:g}: 경계 해제"))
                tags.append("경계 해제")
                arm = None
            elif (state == OFF and not arm.consumed and v <= p.vxn_trigger_ratio * arm.post_max
                  and b.vxn_sma is not None and v < b.vxn_sma):
                ratio = arm.post_max / arm.median if arm.median else None
                if ratio is not None and ratio >= p.spike_tqqq:
                    target = "TQQQ"
                elif ratio is not None and ratio >= p.spike_qqq:
                    target = "QQQ"
                else:
                    target = None
                if trigger and trigger.active:
                    for t in trigger.tranches:
                        if t.status == PENDING:
                            t.status = CANCELED
                    trigger.canceled, trigger.cancel_reason = b.d, "새 발동으로 대체"
                trigger = Trigger(b.d, arm.arm_date, arm.post_max, arm.median, ratio, target)
                if target:
                    trigger.tranches = [Tranche(1), Tranche(2), Tranche(3)]
                arm.consumed = True
                ratio_txt = f"{ratio:.2f}" if ratio is not None else "계산 불가"
                dest_txt = {"TQQQ": "TQQQ로 3회 분할 투입", "QQQ": "QQQ로 3회 분할 투입"}.get(
                    target, "투입하지 않고 회복 확인까지 대기")
                events.append(Event(b.d, "발동", f"VXN {v:.2f} ≤ 최고치 {arm.post_max:.2f}×{p.vxn_trigger_ratio:g}, "
                                    f"10일선 {b.vxn_sma:.2f} 아래: 투매 확인 발동(급등 배율 {ratio_txt} → {dest_txt})"))
                tags.append("발동")

        # 3) 상승 다이버전스(OFF): 최근 40거래일 종가 저점보다 낮은데 RSI는 5포인트 이상 높음
        if state == OFF and i >= p.divergence_lookback:
            lo = min(range(i - p.divergence_lookback, i), key=lambda k: (bars[k].close, -k))
            lo_bar = bars[lo]
            if (b.close < lo_bar.close and lo_bar.rsi_d is not None
                    and b.rsi_d >= lo_bar.rsi_d + p.divergence_rsi_gap):
                divergence_today = {"low_date": lo_bar.d, "low_close": lo_bar.close, "low_rsi": lo_bar.rsi_d}
                tags.append("상승 다이버전스")

        # 4) 투매 확인 분할 투입 일정(매일 확인, 신호 다음 거래일 시가 집행)
        if trigger and trigger.target and trigger.active:
            for t in trigger.tranches:
                if t.status != PENDING:
                    continue
                prev = trigger.tranches[t.n - 2] if t.n > 1 else None
                if prev is not None and prev.status != SIGNALED:
                    break
                if t.due_date is None:
                    if t.n == 1:
                        t.due_date = b.d
                    elif judge and b.d >= prev.signal_date + timedelta(days=p.tranche_gap_days):
                        t.due_date = b.d
                    elif (t.n == 2 and divergence_today and prev.signal_date < b.d
                          and b.rsi_d >= p.rsi_floor):
                        t.due_date, t.advanced = b.d, True
                if t.due_date is not None:
                    if b.rsi_d >= p.rsi_floor:
                        t.status, t.signal_date = SIGNALED, b.d
                        tranche_today = t
                        how = " (상승 다이버전스로 앞당김)" if t.advanced else ""
                        events.append(Event(b.d, f"{t.n}차 투입", f"투매 확인 {t.n}차: 다음 거래일 시가에 대기자금을 "
                                            f"{trigger.target}로 투입{how}"))
                        tags.append(f"{t.n}차 투입")
                    elif not t.deferred_rsi:
                        t.deferred_rsi = True
                        events.append(Event(b.d, f"{t.n}차 연기", f"일봉 RSI {b.rsi_d:.1f} < {p.rsi_floor:g}: "
                                            f"투매 확인 {t.n}차를 RSI 30 이상 마감까지 미룸"))
                break

        # 5) 회복 확인 집행(OFF→ON 판정일부터 3회 적립일)
        if (recovery and state == ON and recovery.stopped is None and not recovery.finished(p.recovery_steps)
                and judge and (recovery.last_step is None or (b.d - recovery.last_step).days >= recovery_min_days)):
            k = recovery.steps_done + 1
            frac = 1.0 / (p.recovery_steps - k + 1)
            recovery.steps_done, recovery.last_step = k, b.d
            recovery.step_dates.append(b.d)
            recovery_step_today = (k, frac)
            events.append(Event(b.d, f"회복 {k}차", f"회복 확인 {k}차: 대기자금 잔액의 {_frac_text(frac)}을 그날 배수대로 집행"))
            tags.append(f"회복 {k}차")

        # 6) 정기 적립분 배분: 판정일에 m과 행선지를 확정, 다음 판정일까지 고정
        verdicts = [disparity_verdict(b, state, p), rsi_verdict(b, state, p), vxn_verdict(b, p)]
        m, dest, binding = combine(verdicts)
        today_alloc = Allocation(b.d, state, verdicts, m, dest, binding)
        if judge:
            if period is not None and frequency != DAILY and period.tqqq_status == PENDING:
                closed_today = period
                if b.rsi_d >= p.rsi_floor:
                    period.tqqq_status, period.tqqq_signal_date = "주기 말 매수", b.d
                    events.append(Event(b.d, "TQQQ 집행", "주기 안에 눌림일이 없어 판정일 종가 RSI 30 이상 확인 후 TQQQ 몫 매수"))
                    tags.append("TQQQ 주기 말 매수")
                else:
                    period.tqqq_status = "대기자금 이전"
                    events.append(Event(b.d, "TQQQ 보류", f"주기 말 일봉 RSI {b.rsi_d:.1f} < {p.rsi_floor:g}: TQQQ 몫을 대기자금으로 옮김"))
                    tags.append("TQQQ 대기자금")
            period = Period(b.d, today_alloc)
            if m > 0:
                if frequency == DAILY:
                    period.tqqq_status = "매수" if b.rsi_d >= p.rsi_floor else "대기자금 이전"
                else:
                    period.tqqq_status = PENDING
        # 7) 주·월 적립: 주기 안에서 일봉 RSI 30–45 로 마감한 첫날 → 다음 거래일 시가에 TQQQ 몫 집행
        if (frequency != DAILY and period is not None and period.tqqq_status == PENDING
                and p.rsi_floor <= b.rsi_d <= p.rsi_pullback_high):
            period.tqqq_status, period.tqqq_signal_date = "눌림일 신호", b.d
            events.append(Event(b.d, "TQQQ 눌림일", f"일봉 RSI {b.rsi_d:.1f}(30–45): 다음 거래일 시가에 이번 주기 TQQQ 몫 집행"))
            tags.append("TQQQ 눌림일")

        w = period_weights(period, frequency) if period else weights(0.0, RESERVE)
        pick, hold = pick_from_weights(w)
        if tranche_today is not None and trigger and trigger.target:
            pick, hold = trigger.target, False
        snapshots.append(Snapshot(b.d, state, b.disp, b.rsi_d, b.rsi_w, b.vxn,
                                  period.alloc.m if period else 0.0, period.alloc.dest if period else RESERVE,
                                  pick, hold, tags))

    bar = bars[-1]
    if period is None:      # 주·월 적립인데 데이터가 첫 판정일 전에 끝난 경우: 오늘 값으로 임시 판정
        period = Period(bar.d, today_alloc, "대기" if today_alloc.m > 0 else "없음")
    actions = _actions(period, frequency, trigger, tranche_today, recovery_step_today, today_alloc, bar, p,
                       closed_today, tranche_cap_b)
    res = EngineResult(p, frequency, bars, start, bar, state, state_since, streak, need_streak, judge,
                       period, today_alloc, arm, trigger, recovery, recovery_step_today, divergence_today,
                       tranche_today, actions, "", False, "", events, snapshots, recovery_min_days,
                       tranche_cap_b)
    fin = finalize(res)
    res.pick, res.pick_hold, res.pick_basis = fin.pick, fin.hold, fin.basis
    return res


def _frac_text(frac: float) -> str:
    return {1.0: "전액", 0.5: "1/2"}.get(round(frac, 6), "1/3" if abs(frac - 1 / 3) < 1e-9 else f"{frac:.0%}")


def period_weights(period: Period, frequency: str) -> dict:
    """지금 적용 중인 판정의 적립액 B 대비 비중(매일 적립에서 RSI 30 미만이면 TQQQ 몫은 대기자금)."""
    a = period.alloc
    if frequency == DAILY and period.tqqq_status == "대기자금 이전":
        return weights(a.m, a.dest, tqqq_to=RESERVE)
    return weights(a.m, a.dest)


def _actions(period: Period, frequency: str, trigger: Optional[Trigger], tranche_today: Optional[Tranche],
             recovery_step: Optional[tuple], today: Allocation, bar: Bar, p: RuleParams,
             closed_today: Optional[Period] = None, tranche_cap_b: float = 3.0) -> list:
    """다음 거래일 시가에 할 일(마지막 거래일 기준)."""
    acts: list = []
    if closed_today is not None:   # 주·월 적립: 오늘 판정일에 끝난 직전 주기의 TQQQ 몫
        old = closed_today.alloc
        if closed_today.tqqq_status == "주기 말 매수":
            acts.append(Action("직전 주기 TQQQ 몫", "적립액 B", old.m, {"TQQQ": 1.0},
                               f"{cal.fmt_md(closed_today.judge_date)} 판정분: 주기 안에 눌림일이 없어 오늘 종가 RSI 30 이상 확인 후 집행"))
        else:
            acts.append(Action("직전 주기 TQQQ 몫", "적립액 B", old.m, {RESERVE: 1.0},
                               f"{cal.fmt_md(closed_today.judge_date)} 판정분: 주기 말 일봉 RSI 30 미만이라 사지 않고 대기자금으로 옮김"))
    a = period.alloc
    if frequency == DAILY or period.judge_date == bar.d:
        w = period_weights(period, frequency)
        note = ""
        if frequency != DAILY and a.m > 0:
            if period.tqqq_status == "눌림일 신호":
                note = "TQQQ 몫은 오늘이 눌림일(일봉 RSI 30–45)이라 다음 거래일 시가에 집행"
            else:
                note = "TQQQ 몫은 다음 판정일 전까지 일봉 RSI 30–45로 마감한 첫날의 다음 거래일 시가에 집행"
        elif frequency == DAILY and period.tqqq_status == "대기자금 이전":
            note = f"일봉 RSI {bar.rsi_d:.1f} < {p.rsi_floor:g}(투매 진행 중)이라 TQQQ 몫은 사지 않고 대기자금으로 옮김"
        acts.append(Action("정기 적립", "적립액 B", 1.0, w, note))
    elif period.tqqq_status in ("눌림일 신호",) and period.tqqq_signal_date == bar.d:
        acts.append(Action("TQQQ 몫 집행", "적립액 B", a.m, {"TQQQ": 1.0},
                           f"{cal.fmt_md(period.judge_date)} 판정분 TQQQ 몫(B의 {a.m:g}배)을 다음 거래일 시가에 집행"))
    if tranche_today is not None and trigger is not None and trigger.target:
        cap = f"{tranche_cap_b:g}B"
        if tranche_today.n == 1:
            note = f"오늘 대기자금 잔액 A의 1/3(회당 최대 {cap}). 2·3차도 이 금액(A/3)으로 고정"
        else:
            note = (f"1차 때와 같은 금액(1차 집행일 잔액 A의 1/3, 회당 최대 {cap}). "
                    "1차 이후 새로 쌓인 대기자금은 여기에 넣지 않고 회복 확인 때 집행")
        acts.append(Action(f"투매 확인 {tranche_today.n}차", "대기자금", 1 / 3, {trigger.target: 1.0}, note))
    if recovery_step is not None:
        k, frac = recovery_step
        w = weights(today.m, today.dest)
        if bar.rsi_d < p.rsi_floor and w["TQQQ"] > 0:
            w = weights(today.m, today.dest, tqqq_to=RESERVE)
        acts.append(Action(f"회복 확인 {k}차", "대기자금", frac, w, f"대기자금 잔액의 {_frac_text(frac)}을 오늘 배수 m={today.m:g}로 집행"))
    return acts


@dataclass
class Final:
    """메일에 쓰는 최종 결정(TQQQ 비중 상한까지 반영)."""
    weights: dict          # 이번 적립분(정기) 비중
    actions: list          # 다음 거래일 시가 집행 항목
    pick: str
    hold: bool             # True: 규칙상 매수 보류(대기자금), pick 은 상대적 차선
    basis: str
    cap_applied: bool      # TQQQ 비중 상한 때문에 실제로 바뀐 몫이 있는가
    period_view: bool      # True: 주·월 적립의 판정일이 아닌 날(배분은 적용 중인 주기 판정 기준)


def _redirect(split: dict, to: str) -> dict:
    new = dict(split)
    t = new.pop("TQQQ", 0.0)
    if t > 0:
        new[to] = new.get(to, 0.0) + t
    return new


def finalize(res: "EngineResult", cap_over: bool = False) -> Final:
    """정기 적립 비중·추가 집행 항목에 TQQQ 비중 상한을 반영하고, 그 결과로 선정 종목을 정합니다.

    문서: 상한을 넘으면 그 주기의 TQQQ 매수분은 전액 QQQ로 보내고, 투매 확인 분할분이라면 상한을 넘는 몫은 대기자금에 남깁니다.
    """
    regular = next((x for x in res.actions if x.kind == "정기 적립"), None)
    w = dict(regular.split) if regular else period_weights(res.period, res.frequency)
    cap_applied = False
    actions = []
    for x in res.actions:
        split, note = dict(x.split), x.note
        if cap_over and split.get("TQQQ", 0) > 0:
            cap_applied = True
            if x.kind.startswith("투매 확인"):
                split = _redirect(split, RESERVE)
                note = (note + ". " if note else "") + "TQQQ 비중 상한을 넘어 이번 분할분은 사지 않고 대기자금에 남김"
            else:
                split = _redirect(split, "QQQ")
                note = (note + ". " if note else "") + "TQQQ 비중 상한을 넘어 TQQQ 몫은 QQQ로 보냄"
        actions.append(Action(x.kind, x.source, x.fraction, split, note))
    if cap_over and w.get("TQQQ", 0) > 0:
        w, cap_applied = _redirect(w, "QQQ"), True

    target = res.trigger.target if res.trigger is not None else None
    tranche_act = next((x for x in actions if x.kind.startswith("투매 확인")), None)
    if tranche_act is not None and target and tranche_act.split.get(target, 0) > 0:
        return Final(w, actions, target, False, f"{tranche_act.kind} 투입일: 대기자금을 {target}로 투입",
                     cap_applied, regular is None)
    pick, hold = pick_from_weights(w)
    if hold:
        basis = "규칙상 이번 적립분은 매수하지 않고 대기자금으로 모읍니다. 꼭 사야 한다면 세 ETF 중 변동성·차입 비용이 가장 작은 QQQ"
    elif w.get(pick, 0) >= 1.0 - 1e-9:
        basis = f"이번 적립분 전액이 {pick}"
    else:
        basis = f"비중이 가장 큰 종목(동률이면 레버리지가 낮은 쪽): {pick} {w[pick]:.0%}"
    if cap_applied and not hold:
        basis += " (TQQQ 비중 상한으로 TQQQ 몫을 QQQ로 옮긴 뒤 기준)"
    return Final(w, actions, pick, hold, basis, cap_applied, regular is None)
