"""메일 본문(HTML·텍스트)과 기록용 JSON 생성.

메일 본문은 easy.py 가 만든 쉬운 말(EasyMail)을 HTML과 텍스트로 각각 그립니다. 오늘의 답은 과거를 센 결과(chances.py)이고,
지표 규칙(strategy.py)의 자세한 분석(Section → 문단·목록·표)은 참고용으로 'TQQQ 매수 신호' 앱이 읽는 데이터 블록에만 담습니다.
"""
from __future__ import annotations

import base64
import html
import json
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta
from typing import Optional

from . import market_calendar as cal
from .analysis import Holdings, Relationship
from .chances import BIG_DROP, MONTH, NOTHING, RISK_LIMIT, Outlook
from .config import money
from .data_sources import ETF_SYMBOLS, MarketData
from .easy import EasyMail, build_easy
from .strategy import (CANCELED, DAILY, FREQ_LABEL, MONTHLY, OFF, ON, PENDING, RESERVE, SIGNALED, WEEKLY, Bar,
                       EngineResult, Final, combine, disparity_verdict, rsi_verdict, rsi_zone, vxn_verdict)

UP, DOWN = "#C8372D", "#2A6FDB"           # 한국 주식 화면처럼 빨강 = 오름, 파랑 = 떨어짐(색약이어도 구분되는 짝)
ORDER = ("TQQQ", "QLD", "QQQ", RESERVE)

DISCLAIMER = (
    "면책 조항: 이 메일은 공개 시세로 지난 기록을 세고 사용자가 정한 예시 규칙(200일 이격도·RSI·VXN 결합 규칙)을 기계적으로 "
    "적용한 자동 계산 결과이며, 특정 금융상품의 매수·매도 권유나 개인의 재무 상황·투자 목적·위험 감내도를 고려한 투자자문이 아닙니다. "
    "프로그램 작성자는 투자자문업 인가나 등록을 받은 전문가가 아닙니다. 규칙의 기준값은 과거 데이터와 수학적 도출에 근거한 예시 "
    "설계값으로 결합 규칙 전체는 백테스트로 검증되지 않았고, 과거 성과는 미래 수익을 보장하지 않으며, 무료 공개 데이터에는 "
    "오류·지연·누락이 있을 수 있습니다. QLD·TQQQ 같은 일일 리셋 레버리지 ETF는 변동성·차입 비용 때문에 기초지수가 제자리로 "
    "돌아와도 손실이 남을 수 있고 원금 대부분을 잃을 수 있으며, 해외 ETF 투자에는 환율·세금·거래 비용 위험이 더해집니다. "
    "실제 투자 결정은 본인의 판단과 책임 아래 내리시고, 필요하면 공인된 투자 전문가와 상담하시기 바랍니다."
)


# ── 내용 구조 ──────────────────────────────────────────────────────────────
@dataclass
class Table:
    headers: list
    rows: list
    note: str = ""


@dataclass
class Section:
    title: str
    blocks: list = field(default_factory=list)    # str(문단) | list[str](목록) | Table


@dataclass
class Summary:
    """오늘의 답을 앱·실행 요약에 맞춘 모양."""
    pick: str            # 쉬는 날에도 ETF 하나(QQQ)를 적고 hold 로 구분합니다.
    hold: bool
    weights: dict        # 이번 적립분 비중
    headline: str
    basis: str
    orders: str          # 다음 거래일 시가에 낼 주문
    lines: list          # (라벨, 값) 공개 실행 화면에도 나가므로 금액·보유 정보는 넣지 않습니다.
    alerts: list         # 굵게 보일 경고·이벤트 문장


@dataclass
class Report:
    subject: str
    easy: EasyMail       # 메일에 보이는 내용
    summary: Summary     # 앱·실행 요약용
    sections: list       # 앱용 자세한 분석
    warnings: list
    text: str = ""
    html: str = ""
    data: dict = field(default_factory=dict)
    app: dict = field(default_factory=dict)      # 'TQQQ 매수 신호' 앱이 메일에서 읽는 데이터


# 메일 텍스트 파트 끝에 붙이는 앱 연동 데이터(JSON을 base64로 감쌈 → 메일 전달 과정의 공백 정리에도 안전)
APP_BLOCK_BEGIN = "TQQQ-SIGNAL-DATA-V1-BEGIN"
APP_BLOCK_END = "TQQQ-SIGNAL-DATA-V1-END"


def encode_app_block(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    b64 = base64.b64encode(raw).decode("ascii")
    body = [b64[i:i + 76] for i in range(0, len(b64), 76)]
    return "\n".join(["----- 앱 연동 데이터(TQQQ 매수 신호 앱이 읽는 부분입니다. 지우거나 고치지 마세요) -----",
                      APP_BLOCK_BEGIN, *body, APP_BLOCK_END])


def decode_app_block(text: str) -> Optional[dict]:
    """메일 텍스트에서 앱 데이터 블록을 찾아 되돌립니다(시험·점검용, 앱도 같은 방식으로 읽음)."""
    start, end = text.find(APP_BLOCK_BEGIN), text.find(APP_BLOCK_END)
    if start < 0 or end < start:
        return None
    b64 = "".join(text[start + len(APP_BLOCK_BEGIN):end].split())
    return json.loads(base64.b64decode(b64).decode("utf-8"))


# ── 숫자 표시 ──────────────────────────────────────────────────────────────
def f1(x: Optional[float]) -> str:
    return "—" if x is None else f"{x:.1f}"


def f2(x: Optional[float]) -> str:
    return "—" if x is None else f"{x:.2f}"


def sp(x: Optional[float], digits: int = 1) -> str:
    return "—" if x is None else f"{x:+.{digits}f}%"


def mult_text(m: float) -> str:
    return f"{m:g}배"


def weights_text(w: dict) -> str:
    parts = [f"{k} {w[k]:.0%}" for k in ORDER if w.get(k, 0) > 1e-9]
    return " · ".join(parts) if parts else "없음"


def us_open_kst(d: date) -> datetime:
    """미국 정규장 개장(09:30 ET)을 한국 시간으로."""
    noon_utc = datetime.combine(d, time(12, 0), cal.UTC)
    offset = cal.eastern_offset(noon_utc)
    open_utc = datetime.combine(d, time(9, 30), cal.UTC) - offset
    return open_utc.astimezone(cal.KST)


def _next_judgment(d: date, frequency: str) -> date:
    x = cal.next_trading_day(d)
    if frequency == DAILY:
        return x
    while True:
        if frequency == WEEKLY and cal.last_trading_day_of_week(x) == x:
            return x
        if frequency == MONTHLY and cal.last_trading_day_of_month(x) == x:
            return x
        x = cal.next_trading_day(x)


# ── 본문 구성 ──────────────────────────────────────────────────────────────
def build_report(settings, session: cal.SessionInfo, market: MarketData, res: EngineResult, rel: Relationship,
                 holdings: Optional[Holdings], warnings: list, final: Final, recent: list) -> Report:
    """recent: 최근 며칠의 답(Outlook). 마지막이 오늘, 그 앞이 바로 전 거래일입니다."""
    b, o = res.bar, recent[-1]
    # 데이터가 늦게 들어온 날에도 이미 지난 장을 집행일로 적지 않도록 '마감된 최신 거래일의 다음 거래일' 이후로 잡습니다.
    next_session = max(cal.next_trading_day(b.d), session.next_session)
    open_kst = us_open_kst(next_session)
    holiday_repeat = bool(session.holiday and session.expected == b.d)

    label = f"직전 거래일({cal.fmt_md(b.d)}) 이벤트" if holiday_repeat else "오늘 이벤트"
    alerts = [f"{label} · {e.kind}: {e.text}" for e in res.events if e.d == b.d and e.kind != "시작"]
    if holiday_repeat:
        alerts.insert(0, f"미국 {cal.fmt_md(session.target)}은 {session.holiday} 휴장이라 새 종가가 없습니다. "
                         f"아래는 직전 거래일({cal.fmt_md(b.d)}) 종가 기준 판단이며 직전 메일과 같습니다.")
    if holdings is not None and holdings.over_cap:
        alerts.append("TQQQ 비중이 상한을 넘어 TQQQ는 고르지 않습니다.")
    alerts.extend(warnings)
    summary = _summary(res, final, o, alerts)

    sections = [
        _section_chances(o),
        _section_prices(rel),
        _section_indicators(res, rel),
        _section_combine(res, final, holdings, settings, next_session, final.period_view),
        _section_reserve(res, settings),
        _section_watch(res),
        _section_recent(res),
        _section_data(settings, session, market, res),
    ]

    stale = any(x.last_date < session.expected for x in market.etfs.values())
    easy = build_easy(settings, session, res, rel, final, o, recent[-2], stale, open_kst, _next_judgment(b.d, res.frequency))
    # 'TQQQ 매수 신호' 앱이 제목의 '[TQQQ 신호]'·날짜·'미국 휴장(이름)'으로 메일을 찾고 정리합니다.
    holiday = f"미국 휴장({session.holiday}) · " if holiday_repeat else ""
    subject = f"[TQQQ 신호] {holiday}{cal.fmt_md(b.d)} {easy.title}"

    report = Report(subject, easy, summary, sections, warnings)
    report.data = _json_data(report, session, market, res, rel, final, holdings, next_session, o)
    report.app = _app_payload(report, res, rel, final, session, next_session, open_kst, recent)
    report.text = render_text(report)
    report.html = render_html(report)
    return report


def _sections_json(sections: list) -> list:
    out = []
    for sec in sections:
        blocks = []
        for blk in sec.blocks:
            if isinstance(blk, Table):
                blocks.append({"t": "table", "h": blk.headers, "r": blk.rows, "n": blk.note})
            elif isinstance(blk, list):
                blocks.append({"t": "ul", "x": blk})
            else:
                blocks.append({"t": "h", "x": blk})
        out.append({"title": sec.title, "blocks": blocks})
    return out


def _app_payload(report: Report, res: EngineResult, rel: Relationship, final: Final, session: cal.SessionInfo,
                 next_session: date, open_kst: datetime, recent: list) -> dict:
    """앱 화면에 필요한 값. 금액·보유 수량·메일 주소는 넣지 않습니다(메일 본문과 같은 정보 범위).

    선정·주문·비중은 메일과 같은 오늘의 답이고, 지표 값·구간·투매 확인은 참고용 지표 규칙입니다.
    """
    p, b, a, today = res.params, res.bar, res.period.alloc, report.summary
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    arm, tr = res.arm, res.trigger
    cap = {"armed": arm is not None}
    if arm is not None:
        ratio = arm.post_max / arm.median if arm.median else None
        cap.update({"arm_date": iso(arm.arm_date), "post_max": arm.post_max, "post_max_date": iso(arm.post_max_date),
                    "median": arm.median, "ratio": ratio, "consumed": arm.consumed,
                    "trigger_level": arm.post_max * p.vxn_trigger_ratio,
                    "bucket": ("TQQQ" if ratio is not None and ratio >= p.spike_tqqq else
                               "QQQ" if ratio is not None and ratio >= p.spike_qqq else None)})
    if tr is not None and (b.d - tr.d).days <= 200:
        cap["trigger"] = {"date": iso(tr.d), "ratio": tr.ratio, "target": tr.target, "canceled": iso(tr.canceled),
                          "cancel_reason": tr.cancel_reason,
                          "tranches": [{"n": t.n, "status": t.status, "signal_date": iso(t.signal_date),
                                        "due_date": iso(t.due_date), "advanced": t.advanced} for t in tr.tranches]}
    rc = res.recovery
    recovery = None
    if rc is not None and (b.d - rc.start).days <= 200:
        recovery = {"start": iso(rc.start), "steps_done": rc.steps_done, "steps": p.recovery_steps,
                    "step_dates": [iso(d) for d in rc.step_dates], "stopped": iso(rc.stopped)}
    window = [e for e in res.events if (b.d - e.d).days <= 180 and e.kind != "시작"]
    events = sorted([e for e in window if e.kind not in ROUTINE_EVENTS]
                    + [e for e in window if e.kind in ROUTINE_EVENTS][-4:], key=lambda e: e.d)
    prices = {}
    for sym, q in rel.quotes.items():
        prices[sym] = {"date": iso(q.d), "close": q.close, "change_pct": q.change_pct, "returns": q.returns}
    return {
        "v": 1,
        "subject": report.subject,
        "date": iso(b.d),
        "generated_kst": session.now_kst.isoformat(timespec="minutes"),
        "holiday": session.holiday if session.expected == b.d else None,
        "pick": today.pick, "hold": today.hold, "basis": today.basis, "headline": today.headline,
        "state": res.state, "state_since": iso(res.state_since), "streak": res.streak, "streak_needed": res.streak_needed,
        "m": a.m, "dest": None, "binding": a.binding,        # 감액분(dest)은 오늘의 답과 섞이지 않게 비웁니다.
        "frequency": res.frequency, "judge_date": iso(res.period.judge_date), "period_view": final.period_view,
        "weights": today.weights, "orders": today.orders,
        "next_session": iso(next_session), "open_kst": open_kst.strftime("%m/%d %H:%M"),
        "alerts": today.alerts, "warnings": report.warnings,
        "ind": {"close": b.close, "sma": b.sma, "disp": b.disp, "rsi_d": b.rsi_d, "rsi_w": b.rsi_w,
                "rsi_w_date": iso(b.rsi_w_date), "vxn": b.vxn, "vxn_date": iso(b.vxn_date), "vxn_sma": b.vxn_sma},
        "verdicts": [{"key": v.key, "name": v.name, "mult": v.mult, "dest": v.dest, "zone": v.zone, "reason": v.reason}
                     for v in res.today.verdicts],
        "th": {"exit_below": p.exit_below, "entry_at": p.entry_at, "overheat": p.overheat,
               "extreme": p.extreme_overheat, "weekly_rsi_confirm": p.weekly_rsi_confirm,
               "rsi_floor": p.rsi_floor, "rsi_pullback_high": p.rsi_pullback_high,
               "rsi_overheat": p.rsi_overheat, "rsi_extreme": p.rsi_extreme,
               "vxn_full": p.vxn_full, "vxn_half": p.vxn_half, "vxn_qld": p.vxn_qld,
               "vxn_arm": p.vxn_arm, "vxn_disarm": p.vxn_disarm},
        "prices": prices,
        "rel": {"cost_20d": rel.cost_20d, "cost_1y": rel.cost_1y, "implied_vol_20d": rel.implied_vol_20d,
                "hv20": rel.hv20, "sigma": rel.sigma, "drag": rel.drag, "financing": rel.financing,
                "kelly_3v2": rel.kelly_3v2, "kelly_2v1": rel.kelly_2v1, "tqqq_disp": rel.tqqq_disp,
                "day_multiple": rel.day_multiple},
        "cap": cap,
        "recovery": recovery,
        "watch": ["오늘의 답은 과거에 비슷했던 날을 세어 정합니다. 아래는 참고용 지표 규칙이 바뀌는 조건입니다.",
                  *_section_watch(res).blocks[0]],
        "snapshots": [{"d": iso(s.d), "state": s.state, "disp": s.disp, "rsi_d": s.rsi_d, "vxn": s.vxn, "m": s.m,
                       "dest": s.dest, "tags": s.tags, **dict(zip(("pick", "hold"), _pick(o)))}
                      for s, o in zip(res.snapshots[-len(recent):], recent)],
        "events": [{"d": iso(e.d), "kind": e.kind, "text": e.text} for e in events],
        "sections": _sections_json(report.sections),
        "disclaimer": DISCLAIMER,
    }


def _pick(o: Outlook) -> tuple:
    """(ETF, 보류인가). 쉬는 날에는 가장 얌전한 QQQ를 '보류'로 적습니다."""
    return ("QQQ", True) if o.answer == NOTHING else (o.answer, False)


def _summary(res: EngineResult, final: Final, o: Outlook, alerts: list) -> Summary:
    b, (pick, hold) = res.bar, _pick(o)
    weights, c = {RESERVE if hold else pick: 1.0}, o.chances[pick]
    chance = f"한 달 뒤 오를 가능성 {c.up}%, 떨어질 가능성 {c.down}%(과거에 비슷했던 {o.days:,}일 기준)"
    headline = (f"아무것도 추천하지 않음: 가장 얌전한 QQQ도 {chance}." if hold else f"지금 {pick}를 사면 {chance}.")
    basis = (f"오른 날이 떨어진 날보다 많고, 한 달 만에 {BIG_DROP}% 넘게 떨어진 날이 100번 중 {RISK_LIMIT}번 이하인 것 중 "
             "가장 크게 움직이는 ETF(QQQ는 오른 날이 더 많기만 하면 됨). 지표 규칙은 참고용입니다.")
    orders = []
    for x in final.actions:
        if x.kind == "정기 적립":
            orders.append(f"이번 적립분 {weights_text(weights)}")
        elif x.kind.startswith(("투매 확인", "회복 확인")):
            amount = f"{x.source} 전액" if x.fraction >= 1 - 1e-9 else f"{x.source}의 {_frac(x.fraction)}"
            orders.append(f"{x.kind}: {amount} → {weights_text(weights)}")
    lines = [
        ("기준 종가", f"{cal.fmt_ymd(b.d)} 미국 정규장 마감"),
        ("지금 사면 한 달 뒤 오른 비율", " · ".join(f"{sym} {x.up}%" for sym, x in o.chances.items())),
        (f"한 달 만에 {BIG_DROP}% 넘게 떨어진 비율", " · ".join(f"{sym} {x.big_drop}%" for sym, x in o.chances.items())),
        ("지표(참고)", f"{res.state} · 이격도 {f1(b.disp)} · 일봉 RSI {f1(b.rsi_d)} · 주봉 RSI {f1(b.rsi_w)} · VXN {f2(b.vxn)}"),
    ]
    return Summary(pick, hold, weights, headline, basis, "; ".join(orders) or "새 주문 없음(다음 판정일까지 기다림)", lines, alerts)


def _frac(x: float) -> str:
    if abs(x - 1 / 3) < 1e-9:
        return "1/3"
    if abs(x - 0.5) < 1e-9:
        return "1/2"
    return f"{x:.0%}" if x < 1 - 1e-9 else "전액"


def _section_chances(o: Outlook) -> Section:
    rows = [[sym, f"{c.up}%", f"{c.down}%", f"{c.big_drop}%", f"+{c.gain:.1f}% / -{c.loss:.1f}%", sp(c.average), f"{c.usual_up}%"]
            for sym, c in o.chances.items()]
    table = Table(["지금 사면", "한 달 뒤 오름", "떨어짐", f"{BIG_DROP}% 넘게 떨어짐", "오를 때 / 떨어질 때 평균", "전체 평균", "평소 오름"], rows,
                  f"{cal.fmt_ymd(o.day)} 종가와 비슷했던 {o.days:,}일을 {o.since}년부터 찾아 {MONTH}거래일 뒤를 센 값입니다"
                  "(달러·배당 포함, 세금·수수료·환율 제외).")
    return Section("0. 오늘의 답을 정한 방법", [table, [
        f"비슷한 날: QQQ의 200일 평균 대비 위치(오늘 {sp(o.gap)})와 최근 20일 실현변동성(오늘 연 {o.shake:.1f}%)이 가장 가까운 날.",
        f"고르는 법: 오른 날이 더 많고 {BIG_DROP}% 넘게 떨어진 날이 {RISK_LIMIT}% 이하인 것 중 가장 크게 움직이는 ETF. QQQ는 오른 날이 더 많기만 "
        "하면 되고, QQQ도 아니면 추천하지 않습니다.",
        "QLD(2006년)·TQQQ(2010년)가 생기기 전은 QQQ의 하루 변화에 2배·3배를 곱하고 비용을 뺀 값으로 채웠습니다.",
        "1번부터는 참고용 지표 규칙(이격도·RSI·VXN)입니다. 오늘의 답을 정하지는 않고, 모아 둔 대기자금을 언제 얼마씩 꺼낼지에만 씁니다.",
    ]])


def _section_prices(rel: Relationship) -> Section:
    rows = []
    for sym in ETF_SYMBOLS:
        q = rel.quotes.get(sym)
        if q is None:
            rows.append([sym, "수집 실패", "—", "—", "—", "—"])
            continue
        rows.append([sym, f"${q.close:,.2f} ({cal.fmt_md(q.d)})", sp(q.change_pct, 2),
                     sp(q.returns.get("1개월")), sp(q.returns.get("3개월")), sp(q.returns.get("1년"))])
    tr = all(q.total_return for q in rel.quotes.values()) if rel.quotes else False
    table = Table(["종목", "종가(기준일)", "전일 대비", "1개월", "3개월", "1년"], rows,
                  "기간 수익률은 " + ("배당을 포함한 수정종가" if tr else "종가") + " 기준입니다.")
    bullets = []
    if rel.day_multiple:
        dm = rel.day_multiple
        bullets.append("그날 배율(ETF 수익률 ÷ QQQ 수익률): "
                       + ", ".join(f"{k} {v:.2f}배" for k, v in dm.items())
                       + " — 일일 2·3배 추종이 정상인지 확인하는 값입니다.")
    if rel.cost_20d:
        line = ("최근 20거래일 사후 비용(실제 로그수익률 − 배율 × QQQ 로그수익률): "
                + ", ".join(f"{k} {v:+.2f}%p" for k, v in rel.cost_20d.items()))
        if rel.implied_vol_20d is not None:
            line += (f". TQQQ 값에서 역산한 연 실현변동성은 약 {rel.implied_vol_20d:.0f}%입니다"
                     f"(단기금리 {rel.short_rate:g}%·보수 반영).")
        bullets.append(line)
    if rel.cost_1y:
        bullets.append("최근 1년 사후 비용: " + ", ".join(f"{k} {v:+.1f}%p" for k, v in rel.cost_1y.items())
                       + " — 이미 치른 변동성·차입 비용의 누적 기록이며 저절로 되돌아오지 않습니다.")
    if rel.sigma is not None:
        bullets.append(
            f"앞으로의 비용 예상: VXN {f2(rel.vxn)} → 예상 변동성 σ ≈ 0.87×VXN = {rel.sigma:.1f}%. "
            f"연 변동성 비용(로그) TQQQ 3σ² ≈ {rel.drag['TQQQ']:.1f}%, QLD σ² ≈ {rel.drag['QLD']:.1f}%, "
            f"여기에 차입비용 TQQQ 2r ≈ {rel.financing['TQQQ']:.1f}%, QLD r ≈ {rel.financing['QLD']:.1f}%가 더해집니다"
            + (f" (QQQ 20일 실현변동성 {rel.hv20:.1f}%)." if rel.hv20 is not None else "."))
        bullets.append(
            f"켈리 기준: 지금 변동성이 1년 내내 이어진다면 TQQQ가 QLD보다 유리하려면 연 초과 기대수익(μ−r)이 "
            f"{rel.kelly_3v2:.1f}% 이상, QLD가 QQQ보다 유리하려면 {rel.kelly_2v1:.1f}% 이상이어야 합니다. "
            "VXN 구간 규칙(18·21·25)은 이 경계를 μ−r 연 6–8% 가정으로 환산한 값입니다.")
    if rel.tqqq_disp is not None:
        bullets.append(f"참고: TQQQ 자체 200일 이격도는 {rel.tqqq_disp:.1f}입니다. TQQQ 이격도는 대략 QQQ 이격도의 세제곱에서 "
                       "변동성·차입 비용만큼 낮아진 값이라 97·103·115 기준을 그대로 쓸 수 없습니다. 그래서 판정은 QQQ 이격도로만 합니다.")
    bullets.append("TQQQ ÷ QQQ³ 비율이 낮아졌다고 TQQQ가 '싸다'고 보지 않습니다. 그 비율은 이미 치른 비용의 기록일 뿐입니다.")
    return Section("1. 세 ETF 종가와 가격 관계", [table, bullets])


def _section_indicators(res: EngineResult, rel: Relationship) -> Section:
    p, b = res.params, res.bar
    a = res.today
    vd = {v.key: v for v in a.verdicts}
    week_txt = f"{cal.fmt_md(b.rsi_w_date)} 주 마감" if b.rsi_w_date else "—"
    vxn_note = "" if b.vxn_date == b.d else f" ※{cal.fmt_md(b.vxn_date)} 값"
    rows = [
        [vd["disparity"].name, f"{f1(b.disp)} (QQQ ${b.close:,.2f} ÷ 200일선 ${b.sma:,.2f})", vd["disparity"].zone,
         mult_text(vd["disparity"].mult), vd["disparity"].dest or "—"],
        [vd["rsi"].name, f"일봉 {f1(b.rsi_d)} · 주봉 {f1(b.rsi_w)} ({week_txt})", vd["rsi"].zone,
         mult_text(vd["rsi"].mult), vd["rsi"].dest or "—"],
        [vd["vxn"].name, f"{f2(b.vxn)} (10일선 {f2(b.vxn_sma)}){vxn_note}", vd["vxn"].zone,
         mult_text(vd["vxn"].mult), vd["vxn"].dest or "—"],
    ]
    note = "오늘 종가로 계산한 값입니다."
    if res.frequency != DAILY and res.period.judge_date != b.d:
        note += f" 실제 적용 중인 배수는 {cal.fmt_md(res.period.judge_date)} 판정일 값입니다(다음 판정일까지 고정)."
    blocks: list = [Table(["지표", "오늘 값", "구간", "TQQQ 배수", "감액분"], rows, note)]

    sma = b.sma
    off_line, on_line = sma * p.exit_below / 100, sma * p.entry_at / 100
    disp_lines = [f"상태: {res.state} ({cal.fmt_ymd(res.state_since)}부터). {vd['disparity'].reason}"]
    if res.state == ON:
        disp_lines.append(f"OFF 전환 조건: 판정일 이격도 {p.exit_below:g} 미만, 즉 QQQ 종가 ${off_line:,.2f} 아래 "
                          f"(현재보다 {sp((off_line / b.close - 1) * 100)}).")
        disp_lines.append(f"과열 기준: 이격도 {p.overheat:g}(QQQ ${sma * p.overheat / 100:,.2f}) 이상 0.5배, "
                          f"{p.extreme_overheat:g}(${sma * p.extreme_overheat / 100:,.2f}) 이상 0.25배.")
    else:
        need = res.streak_needed
        unit = "회(월말)" if res.frequency == MONTHLY else "주"
        disp_lines.append(
            f"ON 복귀 조건: 판정일 이격도 {p.entry_at:g} 이상(QQQ ${on_line:,.2f} 이상, 현재보다 {sp((on_line / b.close - 1) * 100)})"
            f" + 주봉 RSI {p.weekly_rsi_confirm:g} 이상(현재 {f1(b.rsi_w)}). 또는 이격도 {p.entry_at:g} 이상이 연속 {need}{unit} "
            f"판정되면 주봉 RSI와 관계없이 전환(현재 연속 {res.streak}{unit}).")
        disp_lines.append("깊은 할인(이격도 90 미만 등)은 그 자체로 매수 신호가 아닙니다. OFF 국면의 TQQQ 매수는 VXN 투매 확인에 맡깁니다.")
    blocks.append("① 200일 이격도 — 추세 국면(ON/OFF)과 과열 감속")
    blocks.append(disp_lines)

    rsi_lines = [vd["rsi"].reason,
                 f"일봉 RSI {f1(b.rsi_d)}: '{rsi_zone(b.rsi_d, p)}' 구간입니다. "
                 "RSI는 '과매도면 산다'가 아니라 '30 미만(투매 진행)이면 사지 않고 30 이상 마감을 확인한 뒤 산다'는 보호 장치로 씁니다."]
    if res.frequency != DAILY:
        rsi_lines.append("주·월 적립에서는 TQQQ 몫을 판정 후 일봉 RSI가 30–45로 마감한 첫날의 다음 거래일 시가에 사고, "
                         "그런 날이 없으면 다음 판정일 종가 RSI가 30 이상일 때 삽니다(30 미만이면 대기자금).")
    if res.state == OFF:
        if res.divergence_today:
            dv = res.divergence_today
            rsi_lines.append(f"상승 다이버전스 발생: QQQ 종가가 {cal.fmt_md(dv['low_date'])} 저점(${dv['low_close']:,.2f})보다 낮은데 "
                             f"일봉 RSI는 그날({dv['low_rsi']:.1f})보다 {p.divergence_rsi_gap:g}포인트 이상 높습니다(매도 압력 약화). "
                             "투매 확인 2차분이 대기 중이면 다음 거래일로 앞당깁니다.")
        else:
            rsi_lines.append("상승 다이버전스(최근 40거래일 종가 저점보다 낮은데 RSI는 5포인트 이상 높은 날)는 오늘 없습니다.")
    rsi_lines.append("RSI는 Wilder 방식(TradingView와 같음)입니다. 국내 HTS의 단순합 방식은 30 미만이 더 자주 나오니 비교할 때 주의하세요.")
    blocks.append("② RSI(14) — 집행 시점, 과열 감속, 투매 중 매수 보류")
    blocks.append(rsi_lines)

    vxn_lines = [vd["vxn"].reason,
                 f"구간 기준: 18 미만 TQQQ 1.0배 / 18–21 TQQQ·QLD 반씩 / 21–25 QLD / 25 이상 QQQ(OFF면 대기자금). "
                 f"현재 VXN {f2(b.vxn)}."]
    vxn_lines.extend(_capitulation_lines(res))
    blocks.append("③ VXN — 변동성 수준에 따른 종목 선택과 공포 정점 포착")
    blocks.append(vxn_lines)
    return Section("2. 지표별 판단", blocks)


def _capitulation_lines(res: EngineResult) -> list:
    p, b = res.params, res.bar
    out = []
    arm = res.arm
    if arm is None:
        out.append(f"투매 확인: 경계 아님. VXN이 {p.vxn_arm:g} 이상으로 마감하면 경계에 들어갑니다(현재 {f2(b.vxn)}).")
    else:
        level = arm.post_max * p.vxn_trigger_ratio
        ratio = arm.post_max / arm.median if arm.median else None
        bucket = ("TQQQ" if ratio is not None and ratio >= p.spike_tqqq else
                  "QQQ" if ratio is not None and ratio >= p.spike_qqq else "투입 안 함")
        out.append(f"투매 확인 경계 중: {cal.fmt_md(arm.arm_date)} 진입, 진입 후 최고 종가 {arm.post_max:.2f}"
                   f"({cal.fmt_md(arm.post_max_date)}). 발동선 = 최고치×{p.vxn_trigger_ratio:g} = {level:.2f}, "
                   f"VXN 10일선 {f2(b.vxn_sma)}.")
        if ratio is not None:
            out.append(f"급등 배율 = 최고치 {arm.post_max:.2f} ÷ 진입 직전 {arm.median_n}거래일 중앙값 {arm.median:.2f} = {ratio:.2f} "
                       f"→ 발동하면 {bucket} (2.0 이상 TQQQ, 1.5–2.0 QQQ, 1.5 미만 투입 안 함).")
        met = b.vxn <= level and b.vxn_sma is not None and b.vxn < b.vxn_sma
        if arm.consumed:
            out.append("이번 경계에서는 이미 발동했습니다. VXN이 진입 후 최고치를 넘으면 발동을 취소하고 다시 기다립니다.")
        elif res.state == ON:
            out.append("ON 상태에서는 발동하지 않고 경계만 유지합니다(OFF가 된 뒤 조건을 처음 충족한 날이 발동일)."
                       + (" 지금은 발동 조건을 충족한 상태입니다." if met else ""))
        else:
            out.append("발동 조건(최고치의 0.8배 이하이면서 10일선 아래 마감): "
                       + ("충족." if met else f"미충족(VXN {f2(b.vxn)} → {level:.2f} 이하이면서 10일선 {f2(b.vxn_sma)} 아래로 마감해야 함)."))
        out.append(f"VXN이 {p.vxn_disarm:g} 미만으로 내려가면 경계를 해제합니다.")
    return out


def _section_combine(res: EngineResult, final: Final, holdings: Optional[Holdings], settings,
                     next_session: date, period_view: bool) -> Section:
    p, b = res.params, res.bar
    a = res.period.alloc
    w, pick, hold = final.weights, final.pick, final.hold
    vd = {v.key: v for v in a.verdicts}
    steps = []
    if res.frequency != DAILY:
        steps.append(f"적립 주기: {FREQ_LABEL[res.frequency]}. 적용 중인 판정일 {cal.fmt_ymd(res.period.judge_date)}, "
                     f"다음 판정일 {cal.fmt_ymd(_next_judgment(b.d, res.frequency))}.")
    steps.append(f"세 지표의 TQQQ 배수: ① 이격도 {mult_text(vd['disparity'].mult)} · ② RSI {mult_text(vd['rsi'].mult)} · "
                 f"③ VXN {mult_text(vd['vxn'].mult)} → 가장 낮은 값 m = {mult_text(a.m)}. "
                 "레버리지는 세 지표가 모두 동의할 때만 늘립니다.")
    if a.m < 1.0:
        steps.append(f"감액분 (1−m) = {1 - a.m:.0%}: 최저 배수를 준 {', '.join(a.binding)}의 행선지 → {a.dest} "
                     "(동률이면 대기자금 → QQQ → QLD 순).")
    else:
        steps.append("감액분 없음: 이번 적립분 전액이 TQQQ 몫입니다.")
    if a.m > 0:
        status = res.period.tqqq_status
        if res.frequency == DAILY:
            if status == "대기자금 이전":
                steps.append(f"집행 확인: 일봉 RSI {f1(b.rsi_d)} < {p.rsi_floor:g}(투매 진행 중)이라 TQQQ 몫은 사지 않고 대기자금으로 옮깁니다.")
            else:
                steps.append(f"집행 확인: 일봉 RSI {f1(b.rsi_d)} ≥ {p.rsi_floor:g}이라 TQQQ 몫을 다음 거래일 시가에 삽니다"
                             + (" (30–45 눌림일)." if b.rsi_d <= p.rsi_pullback_high else "."))
        else:
            if status == "눌림일 신호" and res.period.tqqq_signal_date is not None:
                desc = f"{cal.fmt_md(res.period.tqqq_signal_date)} 눌림일 신호 → 다음 거래일 시가 집행"
            else:
                desc = {PENDING: "아직 눌림일(일봉 RSI 30–45 마감)이 없어 대기 중. 다음 판정일까지 없으면 그날 종가 RSI 30 이상일 때 매수, "
                                 "30 미만이면 대기자금",
                        "주기 말 매수": "주기 말 RSI 30 이상 확인 후 집행",
                        "대기자금 이전": "주기 말 RSI 30 미만으로 대기자금 이전"}.get(status, status)
            steps.append(f"TQQQ 몫 집행 상태: {desc}.")
    cap = settings.tqqq_weight_cap
    if holdings is not None and holdings.cap is not None:
        line = (f"TQQQ 비중 상한: {cal.fmt_md(res.period.judge_date)} 판정일 종가 기준 TQQQ 평가 비중 {holdings.tqqq_weight:.1%}"
                f"(대기자금 포함 계좌 ${holdings.total:,.0f}), 상한 {holdings.cap:.0%}.")
        if holdings.over_cap:
            line += (" 상한을 넘었으므로 이번 주기의 TQQQ 몫은 전액 QQQ로 보내고, 투매 확인 분할분은 대기자금에 남깁니다."
                     if final.cap_applied else " 상한을 넘었지만 오늘은 TQQQ 매수 몫이 없어 바뀌는 것이 없습니다.")
        else:
            line += " 상한 안이라 그대로 집행합니다(분할분이 많아 상한을 넘게 되면 넘는 몫은 대기자금에 남기세요)."
        steps.append(line)
    elif cap is not None:
        steps.append("TQQQ 비중 상한: 상한은 설정했지만 보유 수량(HOLDINGS)이 없어 점검을 생략했습니다.")
    elif holdings is not None:
        steps.append(f"TQQQ 비중 상한: 상한(TQQQ_WEIGHT_CAP)이 없어 점검을 생략했습니다(현재 TQQQ 평가 비중 {holdings.tqqq_weight:.1%}).")
    else:
        steps.append("TQQQ 비중 상한: 보유 수량(HOLDINGS)과 상한(TQQQ_WEIGHT_CAP)이 설정되지 않아 점검을 생략했습니다.")
    if hold:
        steps.append("지표 규칙의 선정(참고): 규칙상 이번 적립분은 매수하지 않고 대기자금으로 모읍니다. 세 ETF 중 하나를 꼭 고른다면 변동성·차입 비용이 "
                     "가장 작은 QQQ가 상대적으로 가장 덜 불리합니다.")
    else:
        steps.append(f"지표 규칙의 선정(참고): {pick} — {final.basis}.")
    blocks: list = [steps]
    B = settings.dca_amount
    rows = []
    for k in ORDER:
        if w.get(k, 0) > 1e-9:
            rows.append([k, f"{w[k]:.0%}", money(B * w[k], settings.currency) if B else "—"])
    if period_view:
        note = (f"{cal.fmt_md(res.period.judge_date)} 판정분 배분입니다. QQQ·QLD 몫은 판정 다음 거래일 시가에 이미 샀고, "
                "TQQQ 몫은 위 집행 상태를 따릅니다.")
    elif res.frequency == DAILY:
        note = f"집행: {cal.fmt_md(next_session)} 미국 시가."
    else:
        note = (f"QQQ·QLD 몫은 {cal.fmt_md(next_session)} 미국 시가에 사고, TQQQ 몫은 일봉 RSI 30–45 눌림일의 다음 거래일 시가에 삽니다.")
    blocks.append(Table(["행선지", "적립액 B 대비", "금액"], rows,
                        note + ("" if B else " 금액은 DCA_AMOUNT 를 설정하면 표시됩니다.")))
    others = [x for x in final.actions if x.kind != "정기 적립"]
    if others:
        items = []
        for x in others:
            amount = ""
            if x.kind.startswith("투매 확인"):
                tranche_n = x.kind.replace("투매 확인", "").strip()
                if tranche_n == "1차" and settings.reserve_balance:
                    amt = settings.reserve_balance / 3
                    if B:
                        amt = min(amt, res.tranche_cap_b * B)
                    amount = f" ≈ {money(amt, settings.currency)}(설정한 대기자금 {money(settings.reserve_balance, settings.currency)} 기준)"
                elif tranche_n != "1차":
                    amount = "(1차 투입액과 같은 금액)"
                items.append(f"{x.kind}: 대기자금 A의 1/3{amount} → {weights_text(x.split)}. {x.note}")
                continue
            if x.source == "대기자금" and settings.reserve_balance:
                amount = f" ≈ {money(settings.reserve_balance * x.fraction, settings.currency)}"
            elif x.source == "적립액 B" and B:
                amount = f" ≈ {money(B * x.fraction, settings.currency)}"
            items.append(f"{x.kind}: {x.source}의 {_frac(x.fraction)}{amount} → {weights_text(x.split)}. {x.note}")
        blocks.append("오늘 종가로 생긴 추가 집행")
        blocks.append(items)
    return Section("3. 지표 규칙으로 보면(참고)", blocks)


def _section_reserve(res: EngineResult, settings) -> Section:
    p, b = res.params, res.bar
    lines = []
    tr = res.trigger
    cap_b = f"{res.tranche_cap_b:g}"
    if tr is not None and (b.d - tr.d).days <= 200:
        ratio = f"{tr.ratio:.2f}" if tr.ratio is not None else "계산 불가"
        head = (f"투매 확인 발동 {cal.fmt_ymd(tr.d)}: 경계 진입 {cal.fmt_md(tr.arm_date)}, 최고치 {tr.post_max:.2f}, "
                f"급등 배율 {ratio} → " + (f"{tr.target}로 3회 분할 투입" if tr.target else "투입하지 않음(회복 확인까지 대기)"))
        if tr.canceled:
            head += f" · {cal.fmt_md(tr.canceled)} {tr.cancel_reason}"
        lines.append(head)
        for t in tr.tranches:
            if t.status == SIGNALED:
                lines.append(f"  {t.n}차: {cal.fmt_md(t.signal_date)} 신호 → 다음 거래일 시가 집행" + (" (다이버전스로 앞당김)" if t.advanced else ""))
            elif t.status == CANCELED:
                lines.append(f"  {t.n}차: 취소")
            else:
                prev = tr.tranches[t.n - 2] if t.n > 1 else None
                if t.due_date is not None:
                    lines.append(f"  {t.n}차: 일정 도래({cal.fmt_md(t.due_date)}), 일봉 RSI 30 이상 마감을 기다리는 중")
                elif prev is not None and prev.signal_date is not None:
                    due = prev.signal_date + timedelta(days=p.tranche_gap_days)
                    lines.append(f"  {t.n}차: {cal.fmt_md(due)} 이후 첫 적립일 예정"
                                 + (" (상승 다이버전스가 나오면 앞당김)" if t.n == 2 else ""))
                else:
                    lines.append(f"  {t.n}차: 앞 회차 집행 뒤 4주")
        lines.append(f"회당 금액: 1차 집행일 대기자금 잔액 A의 1/3, 단 회당 최대 {cap_b}B"
                     + (" (매일 적립이라 3주치 적립액에 해당하는 15B를 상한으로 씀)" if res.frequency == DAILY else "") + ".")
    rc = res.recovery
    if rc is not None and (b.d - rc.start).days <= 200:
        done = ", ".join(cal.fmt_md(d) for d in rc.step_dates) or "없음"
        line = f"회복 확인(OFF→ON) {cal.fmt_ymd(rc.start)}: 집행 {rc.steps_done}/{p.recovery_steps}회 ({done})"
        if rc.stopped:
            line += f" · {cal.fmt_md(rc.stopped)} 다시 OFF가 되어 중단"
        elif rc.steps_done < p.recovery_steps:
            gap = f"직전 회차로부터 {res.recovery_min_days}일 이상 지난 " if res.recovery_min_days else ""
            line += f" · 다음 회차: {gap}다음 판정일"
        lines.append(line)
        lines.append("회복 확인 회차별 금액: 대기자금 잔액의 1/3 → 남은 금액의 1/2 → 남은 전액, 각 회차는 그날 배수 m만큼 TQQQ, 나머지는 그날 행선지로.")
    if not lines:
        lines.append("진행 중인 대기자금 투입 일정이 없습니다.")
    lines.append("대기자금이 쌓이는 경우: OFF 국면의 적립분, 그리고 집행 시점에 일봉 RSI가 30 미만이라 사지 못한 TQQQ 몫. "
                 "풀리는 경로: VXN 투매 확인(OFF 중) 또는 회복 확인(OFF→ON).")
    if settings.reserve_balance:
        lines.append(f"설정한 현재 대기자금 잔액: {money(settings.reserve_balance, settings.currency)} (RESERVE_BALANCE).")
    return Section("4. 대기자금 운용(투매 확인·회복 확인)", [lines])


def _combine_for(bar: Bar, p) -> tuple:
    m, dest, _ = combine([disparity_verdict(bar, ON, p), rsi_verdict(bar, ON, p), vxn_verdict(bar, p)])
    return m, dest


def _section_watch(res: EngineResult) -> Section:
    """오늘 값에서 지표 하나만 다른 구간으로 옮겼을 때 결합 결과(m·행선지)가 실제로 바뀌는 조건만 보여 줍니다."""
    p, b = res.params, res.bar
    sma = b.sma
    items = []
    if res.state == ON:
        items.append(f"판정일 QQQ 종가 ${sma * p.exit_below / 100:,.2f}(이격도 {p.exit_below:g}) 미만 → OFF: TQQQ 신규 매수 중단, 적립분은 대기자금.")
        base = _combine_for(b, p)
        cands = [
            (f"이격도 {p.exit_below:g}–{p.entry_at:g}(QQQ ${sma * p.exit_below / 100:,.2f}–${sma * p.entry_at / 100:,.2f})",
             replace(b, disp=(p.exit_below + p.entry_at) / 2)),
            (f"이격도 {p.entry_at:g}–{p.overheat:g}(QQQ ${sma * p.entry_at / 100:,.2f}–${sma * p.overheat / 100:,.2f})",
             replace(b, disp=(p.entry_at + p.overheat) / 2)),
            (f"이격도 {p.overheat:g}–{p.extreme_overheat:g}(QQQ ${sma * p.overheat / 100:,.2f}–${sma * p.extreme_overheat / 100:,.2f})",
             replace(b, disp=(p.overheat + p.extreme_overheat) / 2)),
            (f"이격도 {p.extreme_overheat:g} 이상(QQQ ${sma * p.extreme_overheat / 100:,.2f} 이상)",
             replace(b, disp=p.extreme_overheat + 5)),
        ]
        if b.rsi_d < p.rsi_overheat and b.rsi_w < p.rsi_overheat:
            cands += [(f"일봉 또는 주봉 RSI {p.rsi_overheat:g} 이상", replace(b, rsi_d=(p.rsi_overheat + p.rsi_extreme) / 2)),
                      (f"일봉 RSI {p.rsi_extreme:g} 이상", replace(b, rsi_d=p.rsi_extreme + 2))]
        else:
            cands += [(f"일봉·주봉 RSI 모두 {p.rsi_overheat:g} 미만", replace(b, rsi_d=min(b.rsi_d, 60.0), rsi_w=min(b.rsi_w, 60.0)))]
            if b.rsi_d < p.rsi_extreme:
                cands.append((f"일봉 RSI {p.rsi_extreme:g} 이상", replace(b, rsi_d=p.rsi_extreme + 2)))
            else:
                cands.append((f"일봉 RSI {p.rsi_overheat:g}–{p.rsi_extreme:g}", replace(b, rsi_d=(p.rsi_overheat + p.rsi_extreme) / 2)))
        cands += [(f"VXN {p.vxn_full:g} 미만", replace(b, vxn=p.vxn_full - 2)),
                  (f"VXN {p.vxn_full:g}–{p.vxn_half:g}", replace(b, vxn=(p.vxn_full + p.vxn_half) / 2)),
                  (f"VXN {p.vxn_half:g}–{p.vxn_qld:g}", replace(b, vxn=(p.vxn_half + p.vxn_qld) / 2)),
                  (f"VXN {p.vxn_qld:g} 이상", replace(b, vxn=p.vxn_qld + 5))]
        for label, nb in cands:
            m2, d2 = _combine_for(nb, p)
            if (m2, d2) != base:
                items.append(f"{label} → TQQQ {mult_text(m2)}" + (f", 감액분 {d2}" if d2 else ", 감액분 없음"))
        if base[0] > 0:
            items.append(f"일봉 RSI {p.rsi_floor:g} 미만 마감 → TQQQ 몫 매수 보류(투매 진행 중)"
                         + ("·그날 몫은 대기자금." if res.frequency == DAILY else "."))
        items.append("(위 조건은 다른 지표가 오늘 값 그대로일 때 기준입니다.)")
    else:
        need, unit = res.streak_needed, ("회(월말)" if res.frequency == MONTHLY else "주")
        items.append(f"판정일 QQQ ${sma * p.entry_at / 100:,.2f}(이격도 {p.entry_at:g}) 이상 + 주봉 RSI {p.weekly_rsi_confirm:g} 이상"
                     f"(현재 {f1(b.rsi_w)}), 또는 이격도 {p.entry_at:g} 이상 연속 {need}{unit}(현재 {res.streak}{unit}) → ON 복귀(회복 확인).")
        arm = res.arm
        if arm is None:
            items.append(f"VXN {p.vxn_arm:g} 이상 마감 → 투매 확인 경계 진입(현재 {f2(b.vxn)}).")
        else:
            if not arm.consumed:
                items.append(f"VXN {arm.post_max * p.vxn_trigger_ratio:.2f} 이하이면서 10일선 아래 마감 → 투매 확인 발동.")
            else:
                items.append(f"VXN이 경계 진입 후 최고치 {arm.post_max:.2f}를 넘으면 지금 발동을 취소하고 다시 발동을 기다립니다.")
            items.append(f"VXN {p.vxn_disarm:g} 미만 마감 → 투매 확인 경계 해제.")
        if res.trigger is not None and res.trigger.active:
            items.append(f"일봉 RSI {p.rsi_floor:g} 미만 마감이면 투매 확인 분할분 집행을 30 이상 마감까지 미룹니다.")
        items.append("VXN 구간(18·21·25)은 OFF 국면의 배분을 바꾸지 않습니다. ON으로 돌아온 뒤부터 다시 적용됩니다.")
    return Section("5. 지표 규칙이 바뀌는 조건(참고)", [items])


ROUTINE_EVENTS = ("TQQQ 집행", "TQQQ 눌림일", "TQQQ 보류")


def _section_recent(res: EngineResult) -> Section:
    rows = []
    for s in res.snapshots[-10:]:
        pick = f"{s.pick}(보류)" if s.hold else s.pick
        rows.append([cal.fmt_md(s.d), s.state, f1(s.disp), f2(s.vxn), f"{s.m:g}", pick, ", ".join(s.tags) or ""])
    table = Table(["날짜", "상태", "이격도", "VXN", "m", "선정", "이벤트"], rows,
                  "참고용 지표 규칙을 과거 종가에 적용한 결과라 오늘의 답과 다를 수 있습니다(m은 그날 적용 중인 TQQQ 배수).")
    window = [e for e in res.events if (res.bar.d - e.d).days <= 180 and e.kind != "시작"]
    key = [e for e in window if e.kind not in ROUTINE_EVENTS]            # 상태 전환·투매 확인·회복 확인은 모두 싣고
    routine = [e for e in window if e.kind in ROUTINE_EVENTS][-4:]      # 주·월 적립의 일상 집행 기록은 최근 4건만
    recent = sorted(key + routine, key=lambda e: e.d)
    ev = [f"{cal.fmt_ymd(e.d)} {e.kind}: {e.text}" for e in recent] or ["최근 180일 동안 상태 전환·투매 확인 이벤트가 없습니다."]
    return Section("6. 최근 흐름", [table, "최근 180일 이벤트", ev])


def _section_data(settings, session: cal.SessionInfo, market: MarketData, res: EngineResult) -> Section:
    items = []
    for sym, s in market.etfs.items():
        items.append(f"{sym}: {s.source}, {len(s)}거래일 ({s.dates[0]} ~ {s.last_date})")
    v = market.vxn
    items.append(f"VXN: {v.source}, {len(v)}거래일 ({v.dates[0]} ~ {v.last_date})")
    for n in market.notes:
        items.append(f"참고: {n}")
    items.append(f"적립·판정 주기: {FREQ_LABEL[res.frequency]} (DCA_FREQUENCY={res.frequency})")
    items.append(f"규칙 계산 시작일: {res.bars[res.start].d} (이후 종가를 처음부터 재생해 상태를 계산)")
    items.append(f"실행 시각: {session.now_kst:%Y-%m-%d %H:%M} KST (미국 동부 {session.now_et:%m/%d %H:%M} {session.now_et.tzname()})")
    items.append("이격도 = QQQ 종가 ÷ 200일 단순이동평균 × 100. RSI(14)는 Wilder 방식, 주봉은 그날까지 마감된 주의 마지막 거래일 종가 기준.")
    items.append("규칙 원문: docs/strategy.md(QQQ·QLD·TQQQ 적립식 투자를 위한 TQQQ 매수 타이밍 보조지표 3선).")
    return Section("7. 데이터와 계산 기준", [items])


def _json_data(report: Report, session, market, res: EngineResult, rel: Relationship, final: Final, holdings,
               next_session: date, o: Outlook) -> dict:
    b, today = res.bar, report.summary
    return {
        "date": b.d.isoformat(),
        "generated_kst": session.now_kst.isoformat(timespec="seconds"),
        "holiday": session.holiday,
        "next_session": next_session.isoformat(),
        "recommendation": {"title": report.easy.title, "answer": o.answer, "percent": o.percent, "judged": o.day.isoformat(),
                           "similar_days": o.days, "since": o.since, "gap": o.gap, "shake": o.shake,
                           "chances": {sym: asdict(c) for sym, c in o.chances.items()}},
        "pick": today.pick,
        "hold": today.hold,
        "weights": today.weights,
        "indicator_rule": {"pick": final.pick, "hold": final.hold, "basis": final.basis, "weights": final.weights},
        "state": res.state,
        "state_since": res.state_since.isoformat(),
        "frequency": res.frequency,
        "judge_date": res.period.judge_date.isoformat(),
        "m": res.period.alloc.m,
        "dest": res.period.alloc.dest,
        "binding": res.period.alloc.binding,
        "period_view": final.period_view,
        "cap_applied": final.cap_applied,
        "tqqq_weight": holdings.tqqq_weight if holdings else None,
        "indicators": {"close": b.close, "sma200": b.sma, "disparity": b.disp, "rsi_daily": b.rsi_d,
                       "rsi_weekly": b.rsi_w, "rsi_weekly_week": b.rsi_w_date.isoformat() if b.rsi_w_date else None,
                       "vxn": b.vxn, "vxn_date": b.vxn_date.isoformat() if b.vxn_date else None, "vxn_sma10": b.vxn_sma},
        "closes": {sym: {"date": q.d.isoformat(), "close": q.close, "change_pct": q.change_pct}
                   for sym, q in rel.quotes.items()},
        "verdicts": [{"name": v.name, "mult": v.mult, "dest": v.dest, "zone": v.zone} for v in res.period.alloc.verdicts],
        "actions": [{"kind": x.kind, "source": x.source, "fraction": x.fraction, "split": x.split, "note": x.note}
                    for x in final.actions],
        "events_today": [{"kind": e.kind, "text": e.text} for e in res.events if e.d == b.d],
        "sources": {sym: s.source for sym, s in market.etfs.items()} | {"VXN": market.vxn.source},
    }


# ── 렌더링 ─────────────────────────────────────────────────────────────────
NOW_TITLE = "지금 사면 어떻게 될까요?"
PRICES_TITLE = "QQQ, QLD, TQQQ가 뭐예요?"


def render_text(r: Report) -> str:
    m = r.easy
    lines = [r.subject, "", f"오늘의 답: {m.title}", m.summary, *([m.caution] if m.caution else []),
             *(f"! {x}" for x in m.notices), m.asof, "", f"■ {NOW_TITLE}", m.method]
    for x in m.rows:
        lines += [f"- 지금 {x.symbol}를 사면 → 100번 중 {x.up}번 올랐어요. {x.down}번은 떨어졌어요."
                  + (" (오늘의 추천)" if x.picked else ""), f"  {x.detail}"]
    lines += ["", f"■ {m.why_title}", *(f"- {x}" for x in m.why), "", "■ 오늘 할 일", *(f"- {x}" for x in m.todo),
              "", f"■ {m.percent}%는 무슨 뜻이에요?", m.meaning, "", f"■ {PRICES_TITLE}"]
    lines += [f"- {name}: {about} — {close}{f' ({move})' if move else ''}" for name, about, close, move in m.prices]
    lines += ["", m.footer, "", "", encode_app_block(r.app), ""]
    return "\n".join(lines)


def _e(x) -> str:
    return html.escape(str(x), quote=True)


def render_html(r: Report) -> str:
    m = r.easy
    head, _, number = m.title.rpartition(" ")
    line, gray = "border-top:1px solid #EAECF0;", "color:#475467;"

    def card(title: str, *body: str) -> str:
        return ("<div style=\"background:#FFFFFF;border:1px solid #EAECF0;border-radius:14px;padding:18px 20px;margin-top:12px;\">"
                + (f"<div style=\"font-size:18px;font-weight:700;margin-bottom:8px;\">{_e(title)}</div>" if title else "")
                + "".join(body) + "</div>")

    def text(x: str, style: str = "") -> str:
        return f"<div style=\"font-size:16px;{style}\">{_e(x)}</div>"

    def bar(x) -> str:
        part = "height:26px;padding:0 8px;font-size:13px;font-weight:600;color:#FFFFFF;white-space:nowrap;"
        return ("<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" "
                "style=\"width:100%;table-layout:fixed;margin:6px 0;\"><tr>"
                f"<td width=\"{x.up}%\" style=\"{part}background:{UP};border-radius:4px 0 0 4px;border-right:2px solid #FFFFFF;\">"
                f"오름 {x.up}%</td><td width=\"{x.down}%\" align=\"right\" style=\"{part}background:{DOWN};"
                f"border-radius:0 4px 4px 0;\">떨어짐 {x.down}%</td></tr></table>")

    def row(x) -> str:
        badge = ("<span style=\"margin-left:8px;padding:2px 9px;border-radius:999px;background:#101828;color:#FFFFFF;"
                 "font-size:12px;font-weight:600;white-space:nowrap;\">오늘의 추천</span>") if x.picked else ""
        return (f"<div style=\"{line}margin-top:12px;padding-top:12px;\"><div style=\"font-size:16px;\">지금 <b>{_e(x.symbol)}</b>를 사면{badge}</div>"
                f"<div style=\"font-size:19px;font-weight:700;\">100번 중 {x.up}번 올랐어요</div>{bar(x)}"
                f"<div style=\"font-size:14px;{gray}\">{_e(x.detail)}</div></div>")

    cell, small = f"padding:8px 0;{line}vertical-align:top;font-size:15px;", f"font-size:13px;{gray}"
    prices = "".join(f"<tr><td style=\"{cell}\"><b>{_e(name)}</b><div style=\"{small}\">{_e(about)}</div></td>"
                     f"<td style=\"{cell}text-align:right;white-space:nowrap;\">{_e(close)}"
                     f"<div style=\"{small}\">{_e(move)}</div></td></tr>" for name, about, close, move in m.prices)
    notices = "".join("<div style=\"margin-top:12px;padding:10px 12px;background:#FFFAEB;border:1px solid #FEDF89;border-radius:10px;"
                      f"font-size:15px;color:#7A2E0E;\">{_e(x)}</div>" for x in m.notices)
    return "".join([
        "<!DOCTYPE html><html lang=\"ko\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{_e(r.subject)}</title></head><body style=\"margin:0;padding:0;background:#F2F4F7;\">"
        "<div style=\"max-width:560px;margin:0 auto;padding:12px;font-family:'Apple SD Gothic Neo','Malgun Gothic',"
        "'Noto Sans KR',Arial,sans-serif;color:#101828;line-height:1.6;word-break:keep-all;\">",
        card("", f"<div style=\"font-size:15px;{gray}\">오늘의 답</div>"
                 f"<div style=\"font-size:30px;font-weight:800;line-height:1.35;\">{_e(head)} "
                 f"<span style=\"white-space:nowrap;\">{_e(number)}</span></div>"
                 f"<div style=\"margin-top:6px;font-size:18px;font-weight:600;\">{_e(m.summary)}</div>"
                 + (text(m.caution, "margin-top:8px;") if m.caution else "") + notices
                 + f"<div style=\"margin-top:10px;font-size:13px;color:#667085;\">{_e(m.asof)}</div>"),
        card(NOW_TITLE, f"<div style=\"font-size:14px;{gray}\">{_e(m.method)}</div>", *(row(x) for x in m.rows)),
        card(m.why_title, *(text(x, "margin-bottom:8px;") for x in m.why)),
        card("오늘 할 일", *(text(x, "margin-bottom:6px;") for x in m.todo)),
        card(f"{m.percent}%는 무슨 뜻이에요?", text(m.meaning)),
        card(PRICES_TITLE, f"<table role=\"presentation\" style=\"width:100%;border-collapse:collapse;\">{prices}</table>"),
        f"<p style=\"font-size:12px;color:#667085;margin:14px 6px;\">{_e(m.footer)}</p>",
        "</div></body></html>",
    ])
