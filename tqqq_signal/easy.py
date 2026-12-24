"""쉬운 말 메일: 규칙 엔진이 정한 답을 초등학생도 읽을 수 있는 짧은 글로 옮깁니다.

- 답을 고르는 규칙(strategy.py)은 그대로 쓰고 표현만 바꿉니다. 여기서 새로 계산하는 값은 '추천 %' 하나입니다.
- 추천 %: 지난 기록에서 오늘과 답이 같고 시장 모습이 가장 비슷했던 100일을 찾아, 일주일(5거래일) 뒤에도 답이
  그대로였던 날의 비율입니다. '답이 얼마나 확실한가'를 뜻하며, 값이 오를 확률이나 돈을 벌 확률이 아닙니다.
- 모아 둔 돈을 세 번에 나눠 넣는 날(투매 확인 n차)은 하루짜리 답이라 위 방식이 맞지 않습니다. 이날은 모아 둔 돈 중
  이번에 쓰는 몫(33%)을 적습니다.
- 메일에 나가는 문장에는 전문 용어(이격도·RSI·VXN 등)를 쓰지 않습니다(tests/test_easy.py 가 검사).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import pstdev
from typing import Optional

from . import market_calendar as cal
from .analysis import Relationship
from .config import money
from .data_sources import ETF_SYMBOLS
from .strategy import (DAILY, ETFS, LEVERAGE, MONTHLY, OFF, RESERVE, WEEKLY, Action, Bar, EngineResult, Final,
                       RuleParams, Snapshot)

NOTHING = "없음"                          # 아무것도 추천하지 않는 날의 답
GREEN, YELLOW, RED = "초록불", "노란불", "빨간불"

WEEK = 5                                  # 일주일 = 5거래일
SIMILAR_DAYS = 100                        # 찾아볼 비슷한 날의 수
MIN_DAYS = 30                             # 비슷한 날이 이보다 적으면 % 를 적지 않음

ABOUT = {"QQQ": "애플 같은 큰 회사 100곳을 담은 바구니", "QLD": "하루에 QQQ의 2배로 오르내려요",
         "TQQQ": "하루에 QQQ의 3배로 오르내려요"}
FOOTER = ("이 메일은 미리 정해 둔 규칙대로 컴퓨터가 계산한 결과예요. 꼭 사라는 뜻(투자 권유나 투자자문)이 아니고, "
          "틀릴 수도 있어요. 특히 QLD와 TQQQ는 값이 크게 떨어져 돈을 많이 잃을 수 있어요. 마지막 결정은 본인이 해야 해요.")
STALE_NOTICE = "오늘은 새 값이 다 들어오지 않아서, 지난 값으로 계산한 부분이 있어요. 답이 달라질 수 있어요."

DAY_WORD = {DAILY: "날이에요", WEEKLY: "주예요", MONTHLY: "달이에요"}
ORDER_WORD = {1: "첫 번째", 2: "두 번째", 3: "세 번째"}


@dataclass
class Sureness:
    percent: int
    same: int                             # 일주일 뒤에도 답이 그대로였던 날
    days: int                             # 찾아본 비슷한 날
    years: int                            # 찾아본 기간(년)


@dataclass
class Light:
    key: str                              # disparity | rsi | vxn
    name: str                             # 방향 | 속도 | 흔들림
    color: str                            # 초록불 | 노란불 | 빨간불
    text: str
    main: bool = False                    # 오늘 답을 정한 가장 큰 이유인가


@dataclass
class EasyMail:
    answer: str                           # TQQQ | QLD | QQQ | 없음
    title: str                            # "QQQ 추천 55%" · "아무것도 추천하지 않음 85%"
    percent: Optional[int]
    asof: str
    summary: str
    lights: list
    rule: str                             # 신호등에서 답이 나온 까닭
    todo: list
    change: tuple                         # (질문, 답) 언제 사는/멈추는 날로 바뀌는지
    meaning: str                          # % 의 뜻
    prices: list                          # (이름, 설명, 값, 전날보다 얼마나 움직였는지)
    notices: list = field(default_factory=list)
    sureness: Optional[Sureness] = None
    footer: str = FOOTER


# ── 추천 % ─────────────────────────────────────────────────────────────────
def _usual_answer(s: Snapshot) -> str:
    """그날의 평소 답. 모아 둔 돈을 나눠 넣은 날은 하루짜리 답이라 평소 답(쉬기)으로 셉니다."""
    return NOTHING if s.hold or any(t.endswith("차 투입") for t in s.tags) else s.pick


def sureness(snapshots: list) -> Optional[Sureness]:
    """오늘과 답이 같고 시장 모습이 가장 비슷했던 날들 가운데, 일주일 뒤에도 답이 그대로였던 비율."""
    today = len(snapshots) - 1
    answers = [_usual_answer(s) for s in snapshots]
    pool = [i for i in range(today - WEEK) if answers[i] == answers[today]]      # 일주일 뒤 결과를 이미 아는 날만
    if len(pool) < MIN_DAYS:
        return None
    looks = [(s.disp, s.rsi_w, math.log(s.vxn), s.rsi_d) for s in snapshots]
    scale = [pstdev(column) or 1.0 for column in zip(*looks)]
    pool.sort(key=lambda i: sum(((x - y) / k) ** 2 for x, y, k in zip(looks[i], looks[today], scale)))
    near = pool[:SIMILAR_DAYS]
    same = sum(answers[i + WEEK] == answers[today] for i in near)
    years = max(1, round((snapshots[today].d - snapshots[0].d).days / 365.25))
    # 지난날이 모두 같았더라도 앞날에 '반드시'는 없으므로 100% 라고 적지 않습니다.
    return Sureness(min(99, max(1, round(100 * same / len(near)))), same, len(near), years)


# ── 신호등 세 개 ───────────────────────────────────────────────────────────
def lights(bar: Bar, state: str, p: RuleParams = RuleParams()) -> list:
    return [_direction(bar, state, p), _speed(bar, p), _shake(bar, p)]


def _direction(b: Bar, state: str, p: RuleParams) -> Light:
    gap = b.disp - 100
    where = ("QQQ 값이 지난 200일 평균과 거의 같아요." if abs(gap) < 0.05 else
             f"QQQ 값이 지난 200일 평균보다 {abs(gap):.1f}% {'높아요' if gap > 0 else '낮아요'}.")
    if state == OFF:
        color = RED
        why = ("아직 오를 힘이 약해요." if gap < 0 else
               "조금 좋아졌지만 아직 힘이 모자라요." if b.disp < p.entry_at else
               "그런데 정말 좋아진 건지 조금 더 지켜보는 중이에요.")
    elif b.disp < p.exit_below:
        color, why = RED, "오르던 힘이 빠지고 있어요."
    elif b.disp < p.entry_at:
        color, why = YELLOW, "오를지 내릴지 헷갈리는 자리예요."
    elif b.disp < p.overheat:
        color, why = GREEN, "꾸준히 오르는 중이에요."
    else:
        color, why = YELLOW, "너무 많이 올라서 조심해야 해요."
    return Light("disparity", "방향", color, f"{where} {why}")


def _speed(b: Bar, p: RuleParams) -> Light:
    if b.rsi_d < p.rsi_floor:
        return Light("rsi", "속도", RED, "값이 너무 빨리 떨어지고 있어요. 멈출 때까지 기다려야 해요.")
    if b.rsi_d >= p.rsi_overheat or b.rsi_w >= p.rsi_overheat:
        return Light("rsi", "속도", YELLOW, "값이 너무 빨리 올랐어요. 빨리 달리면 지치듯이 쉬어 갈 수 있어요.")
    return Light("rsi", "속도", GREEN, "너무 빨리 오르지도, 너무 빨리 떨어지지도 않아요.")


def _shake(b: Bar, p: RuleParams) -> Light:
    if b.vxn < p.vxn_full:
        color, text = GREEN, "시장이 잔잔해요. 파도가 낮은 바다 같아요."
    elif b.vxn < p.vxn_half:
        color, text = YELLOW, "시장이 조금 흔들려요. 파도가 조금 있는 바다 같아요."
    elif b.vxn < p.vxn_qld:
        color, text = YELLOW, "시장이 꽤 흔들려요. 파도가 제법 있는 바다 같아요."
    elif b.vxn < p.vxn_arm:
        color, text = RED, "시장이 많이 흔들려요. 파도가 높은 바다 같아요."
    else:
        color, text = RED, "시장이 아주 크게 흔들려요. 태풍이 온 바다 같아요."
    return Light("vxn", "흔들림", color, text)


# ── 문장 만들기 ────────────────────────────────────────────────────────────
def _title(answer: str, percent: Optional[int] = None) -> str:
    base = "아무것도 추천하지 않음" if answer == NOTHING else f"{answer} 추천"
    return base if percent is None else f"{base} {percent}%"


def _buys(split: dict) -> list:
    """사는 종목(비중이 큰 순, 같으면 덜 크게 움직이는 쪽부터)."""
    return sorted((e for e in ETFS if split.get(e, 0) > 1e-9), key=lambda e: (-round(split[e], 9), LEVERAGE[e]))


def _step(x: Action) -> int:
    """'투매 확인 2차' → 2"""
    return int("".join(ch for ch in x.kind if ch.isdigit()))


def _summary(final: Final, tranche: Optional[Action], state: str, frequency: str) -> str:
    if tranche is not None:
        if _step(tranche) == 1:
            return f"크게 흔들리던 시장이 가라앉기 시작했어요. 모아 둔 돈의 3분의 1로 {final.pick}를 사는 날이에요."
        return f"모아 둔 돈을 세 번에 나눠 쓰는데, 오늘이 {ORDER_WORD[_step(tranche)]}예요. {final.pick}를 사는 날이에요."
    day = DAY_WORD[frequency]
    if final.hold:
        return ("" if state == OFF else "값이 너무 빨리 떨어지고 있어요. ") + f"지금은 사지 말고 기다리는 {day}."
    w, names = final.weights, _buys(final.weights)
    if w.get(RESERVE, 0) > 1e-9:
        return f"{names[0]}를 사고, 나머지 돈은 모아 두는 {day}."
    if len(names) == 1:
        return f"{names[0]}만 사는 {day}."
    if abs(w[names[0]] - w[names[1]]) < 1e-9:
        return f"{names[0]}와 {names[1]}를 반반 사는 {day}."
    return f"{names[0]}를 많이, {names[1]}를 조금 사는 {day}."


def _rule(final: Final, tranche: Optional[Action], state: str, shake: str) -> str:
    """신호등이 어떻게 오늘의 답이 되었는지."""
    if tranche is not None:
        return ("‘방향’이 아직 빨간불이라 새 돈으로는 사지 않아요. 하지만 크게 흔들렸다가 가라앉을 때는, "
                "모아 둔 돈만 세 번에 나눠 쓰기로 정해 두었어요.")
    if final.hold and state == OFF:
        return "‘방향’이 빨간불이면, 다른 불이 초록이어도 사지 않기로 정해 두었어요."
    if final.hold:
        return "‘속도’가 빨간불이면, 다른 불이 초록이어도 떨어지는 게 멈출 때까지 사지 않기로 정해 두었어요."
    if final.cap_applied:
        return "TQQQ를 이미 많이 갖고 있어서, TQQQ를 더 사지 않고 QQQ로 바꿔 사요."
    if final.pick == "TQQQ":
        return "신호등 세 개가 모두 초록불일 때만 TQQQ를 사요. 오늘이 그런 날이에요."
    tqqq = "줄이고" if final.weights.get("TQQQ", 0) > 1e-9 else "사지 않고"
    if final.pick == "QLD":
        text = f"초록불이 아닌 신호등이 있어요. 그래서 가장 크게 움직이는 TQQQ는 {tqqq}, 그보다 덜 움직이는 QLD를 사요."
    elif shake == RED:
        text = "시장이 많이 흔들릴 때는 크게 움직이는 TQQQ와 QLD가 더 위험해요. 그래서 가장 얌전한 QQQ를 사요."
    else:
        text = f"너무 많이 오른 뒤에는 뚝 떨어질 수 있어요. 그래서 TQQQ는 {tqqq}, 가장 얌전한 QQQ를 사요."
    if final.weights.get(RESERVE, 0) > 1e-9:
        text += " 값이 빨리 떨어지는 중이라 TQQQ를 살 돈은 모아 둬요."
    return text


def _todo(settings, res: EngineResult, final: Final, open_kst: datetime) -> list:
    """규칙이 정한 할 일(final.actions)을 하나씩 쉬운 말로."""
    unit, amount, reserve = settings.currency, settings.dca_amount, settings.reserve_balance
    base = amount or (100 if money(1, unit).startswith("$") else 10000)
    new_money = f"이번에 넣을 돈 {money(base, unit)}" if amount else f"새로 살 돈이 {money(base, unit)} 있다면"
    items, buy_at_open = [], False
    for x in sorted(final.actions, key=lambda x: not x.kind.startswith("투매 확인")):
        names, waiting = _buys(x.split), False
        if x.kind == "정기 적립":
            waiting = "TQQQ" in names and res.frequency != DAILY and res.period.tqqq_status != "눌림일 신호"
            line = ", ".join(f"{e} {money(base * x.split[e], unit)}어치" for e in names)
            saved = x.split.get(RESERVE, 0)
            if not names:
                line = "사지 말고 그대로 모아 두기"
            else:
                line += " 사기" + (f", {money(base * saved, unit)}은 모아 두기" if saved > 1e-9 else "")
            items.append(f"{new_money} → {line}" + (" (TQQQ는 값이 조금 내려오는 날까지 기다렸다가 사기)" if waiting else ""))
        elif x.kind.startswith("투매 확인"):
            if not names:
                items.append("그동안 모아 둔 돈 → 쓰지 말고 그대로 두기 (TQQQ를 이미 많이 갖고 있어서)")
                continue
            part = "첫 번째 때와 같은 금액" if _step(x) > 1 else "3분의 1"
            if _step(x) == 1 and reserve:
                part = money(min(reserve / 3, res.tranche_cap_b * (amount or math.inf)), unit)
            items.append(f"그동안 모아 둔 돈 → {part}만 꺼내서 {names[0]} 사기 (세 번 중 {ORDER_WORD[_step(x)]})")
            each = "하루에 넣는 돈" if res.frequency == DAILY else "한 번에 넣는 돈"
            items.append(f"단, 꺼내는 돈은 {each}의 {res.tranche_cap_b:g}배까지만")
        elif x.kind.startswith("회복 확인"):
            part = {1: "3분의 1을", 2: "남은 돈의 절반을"}.get(_step(x), "남은 돈을 모두")
            if reserve:
                part = f"{money(reserve * x.fraction, unit)}만"
            keep = " (단, TQQQ 살 돈은 그대로 두기)" if x.split.get(RESERVE, 0) > 1e-9 else ""
            items.append("그동안 모아 둔 돈 → " + (f"{part} 꺼내서 위와 똑같이 사기{keep}" if names else "쓰지 말고 그대로 두기"))
        else:       # 주·월 적립에서 미뤄 둔 TQQQ 몫
            items.append("지난번에 미뤄 둔 TQQQ 살 돈 → " + (f"이제 {names[0]} 사기" if names else "사지 말고 모아 두기"))
        buy_at_open = buy_at_open or any(not (waiting and e == "TQQQ") for e in names)
    if not items:
        return ["오늘 새로 살 것은 없어요."]
    if buy_at_open:
        items.append(f"사는 때 → {cal.fmt_md(open_kst.date())} 밤 {open_kst.hour % 12}시 {open_kst.minute}분, "
                     "미국 시장이 열릴 때(한국 시간)")
    return items


def _change(res: EngineResult, final: Final, state: str) -> tuple:
    p, b = res.params, res.bar
    if state == OFF:
        question = "그럼 언제 사요?" if final.hold else "새 돈으로는 언제 사요?"
        line = b.sma * p.entry_at / 100
        if b.close >= line:
            return question, "QQQ가 지금처럼 높은 값을 두 달쯤 지키거나 오르는 힘이 더 세지면, 그때 사요."
        until = f"QQQ가 ${line:,.0f}까지(지금보다 {(line / b.close - 1) * 100:.1f}%) "
        return question, until + ("오르면, 그때 사요." if b.rsi_w >= p.weekly_rsi_confirm else
                                  "오르고, 오르는 힘도 세지면, 그때 사요.")
    if final.hold:
        return "그럼 언제 사요?", "떨어지는 속도가 느려지면, 그때 사요."
    line = b.sma * p.exit_below / 100
    if b.close < line:
        return "언제 멈춰요?", "QQQ가 다시 오르지 못하면, 다음부터는 사지 않아요."
    return "언제 멈춰요?", f"QQQ가 ${line:,.0f} 아래로(지금보다 {(1 - line / b.close) * 100:.1f}%) 내려가면, 그때부터는 사지 않아요."


def _meaning(percent: Optional[int], sure: Optional[Sureness], tranche: Optional[Action]) -> str:
    not_profit = " 돈을 벌 가능성이라는 뜻은 아니에요."
    if tranche is not None:
        saved = "모아 둔 돈" if _step(tranche) == 1 else "처음에 모아 둔 돈"
        return f"{saved} 100원 중 {percent}원만 쓴다는 뜻이에요." + not_profit
    if sure is None:
        return "오늘과 비슷했던 날이 너무 적어서, 얼마나 확실한 답인지 숫자로 적지 못했어요."
    text = (f"답이 얼마나 확실한지를 뜻해요. 지난 {sure.years}년에서 오늘과 가장 비슷했던 날 {sure.days}일을 찾아보니, "
            f"{sure.same}일은 일주일 뒤에도 답이 똑같았어요.")
    if sure.same == sure.days:
        text += " 그래도 ‘반드시’는 없어서 99%로 적었어요."
    elif sure.percent < 60:
        text += " 높지 않으니 답이 곧 바뀔 수도 있어요."
    return text + not_profit


def _prices(rel: Relationship) -> list:
    rows = []
    for sym in ETF_SYMBOLS:
        q = rel.quotes.get(sym)
        c = q.change_pct if q else None
        move = "" if c is None else "그대로예요" if abs(c) < 0.05 else f"{abs(c):.1f}% {'올랐어요' if c > 0 else '내렸어요'}"
        rows.append((sym, ABOUT[sym], f"${q.close:,.2f}" if q else "값을 받지 못했어요", move))
    return rows


def _notices(session: cal.SessionInfo, res: EngineResult, final: Final, warnings: list, next_judgment: date) -> list:
    b, out = res.bar, []
    repeat = bool(session.holiday and session.expected == b.d)
    if repeat:
        out.append(f"미국 시장이 쉬는 날({session.holiday})이라 새 값이 없어요. {cal.fmt_md(b.d)}에 정한 답을 다시 보내요."
                   + ("" if final.hold else " 지난 메일과 같은 내용이니 두 번 사지 마세요."))
    if warnings:
        out.append(STALE_NOTICE)
    if final.period_view:
        out.append(f"이 답은 {cal.fmt_md(res.period.judge_date)}에 정했어요. 다음에 새로 정하는 날은 {cal.fmt_md(next_judgment)}이에요.")
    if len(res.snapshots) > 1 and not repeat and not final.cap_applied:
        before, now = res.snapshots[-2], res.snapshots[-1]
        if (before.pick, before.hold) != (now.pick, now.hold):
            out.append(f"지난번에는 ‘{_title(NOTHING if before.hold else before.pick)}’이었는데, 오늘 바뀌었어요.")
    return out


# ── 한 장으로 모으기 ───────────────────────────────────────────────────────
def build_easy(settings, session: cal.SessionInfo, res: EngineResult, rel: Relationship, final: Final, warnings: list,
               open_kst: datetime, next_judgment: date) -> EasyMail:
    b, period = res.bar, res.period
    # 답은 판정일 값으로 정해지므로, 주·월 적립에서 판정일이 아닌 날에는 신호등도 판정일 값으로 보여 줍니다.
    judge_bar = next(x for x in reversed(res.bars) if x.d == period.judge_date)
    state = period.alloc.state
    lamps = lights(judge_bar, state, res.params)
    tranche = next((x for x in final.actions if x.kind.startswith("투매 확인") and _buys(x.split)), None)
    if tranche is not None:
        main = {"vxn"}
        lamps[2].text = "크게 흔들렸던 시장이 가라앉고 있어요. 태풍이 지나가는 바다 같아요."
    else:
        a = period.alloc
        main = {v.key for v in a.verdicts if a.m < 1.0 and v.mult == a.m and v.dest == a.dest}
        if period.tqqq_status == "대기자금 이전":
            main.add("rsi")
    for lamp in lamps:
        lamp.main = lamp.key in main

    sure = None if tranche is not None else sureness(res.snapshots)
    percent = round(100 * tranche.fraction) if tranche is not None else (sure.percent if sure else None)
    answer = NOTHING if final.hold else final.pick
    return EasyMail(
        answer=answer, title=_title(answer, percent), percent=percent,
        asof=f"{b.d.month}월 {b.d.day}일({cal.WEEKDAY_KO[b.d.weekday()]}) 미국 시장이 끝났을 때의 값으로 계산했어요.",
        summary=_summary(final, tranche, state, res.frequency), lights=lamps,
        rule=_rule(final, tranche, state, lamps[2].color), todo=_todo(settings, res, final, open_kst),
        change=_change(res, final, state), meaning=_meaning(percent, sure, tranche), prices=_prices(rel),
        notices=_notices(session, res, final, warnings, next_judgment), sureness=sure)
