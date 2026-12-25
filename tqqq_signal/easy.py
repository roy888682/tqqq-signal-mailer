"""쉬운 말 메일: 과거를 세어 나온 답(chances.py)을 초등학생도 읽을 수 있는 짧은 글로 옮깁니다.

- 답 옆의 %: 사는 날은 '한 달 뒤 오를 가능성', 쉬는 날은 '한 달 뒤 떨어질 가능성'입니다.
- 그동안 모아 둔 돈은 언제 얼마씩 꺼낼지만 지표 규칙(strategy.py)의 일정을 따르고, 무엇을 살지는 오늘의 답을 따릅니다.
  한 메일에 서로 다른 답이 나오지 않게 하기 위해서입니다.
- 메일에 나가는 문장에는 전문 용어(이격도·RSI·VXN 등)를 쓰지 않습니다(tests/test_easy.py 가 검사).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime

from . import market_calendar as cal
from .analysis import Relationship
from .chances import BIG_DROP, NOTHING, RISK_LIMIT, Outlook
from .config import money
from .data_sources import ETF_SYMBOLS
from .strategy import DAILY, LEVERAGE, Action, EngineResult, Final

ABOUT = {"QQQ": "애플 같은 큰 회사 100곳을 담은 바구니", "QLD": "하루에 QQQ의 2배로 오르내려요",
         "TQQQ": "하루에 QQQ의 3배로 오르내려요"}
FOOTER = ("이 메일은 과거 기록을 컴퓨터가 세어 본 결과예요. 꼭 사라는 뜻(투자 권유나 투자자문)이 아니고, 틀릴 수도 있어요. "
          "특히 QLD와 TQQQ는 값이 크게 떨어져 돈을 많이 잃을 수 있어요. 마지막 결정은 본인이 해야 해요.")
STALE_NOTICE = "오늘은 새 값이 다 들어오지 않아서, 지난 값으로 계산한 부분이 있어요. 답이 달라질 수 있어요."

ORDER_WORD = {1: "첫 번째", 2: "두 번째", 3: "세 번째"}
TIMES_WORD = {6: "여섯", 7: "일곱", 8: "여덟", 9: "아홉", 10: "열"}


@dataclass
class Row:
    """'지금 OOO를 사면' 한 칸."""
    symbol: str
    up: int                               # 100번 중 오른 횟수
    down: int
    detail: str
    picked: bool                          # 오늘의 추천인가


@dataclass
class EasyMail:
    answer: str                           # TQQQ | QLD | QQQ | 없음
    title: str                            # "QQQ 추천 55%" · "아무것도 추천하지 않음 52%"
    percent: int
    asof: str
    summary: str
    caution: str                          # 자신 있는 답이 아닐 때만
    method: str                           # 무엇을 어떻게 세었는지
    rows: list
    why_title: str
    why: list
    todo: list
    meaning: str                          # % 의 뜻
    prices: list                          # (이름, 설명, 값, 전날보다 얼마나 움직였는지)
    notices: list = field(default_factory=list)
    footer: str = FOOTER


# ── 문장 만들기 ────────────────────────────────────────────────────────────
def _name(answer: str) -> str:
    return "아무것도 추천하지 않음" if answer == NOTHING else f"{answer} 추천"


def _summary(o: Outlook) -> str:
    if o.answer == NOTHING:
        return f"지금은 사지 말고 기다리는 날이에요. 셋 중 가장 얌전한 QQQ도 한 달 뒤 떨어질 가능성이 {o.percent}%예요."
    c = o.chances[o.answer]
    return f"지금 {o.answer}를 사면 한 달 뒤 오를 가능성 {c.up}%, 떨어질 가능성 {c.down}%예요."


def _caution(o: Outlook) -> str:
    if o.answer == NOTHING:
        return "거의 반반이라서 쉬는 거예요. ‘꼭 떨어진다’는 뜻은 아니에요." if o.percent <= 55 else ""
    average = o.chances[o.answer].average
    if average < 0.25:
        return ("자신 있는 추천은 아니에요. 오늘과 비슷한 날에 산 결과를 모두 더해 보면 "
                + ("오히려 돈이 줄었어요." if average <= -0.5 else "번 돈이 거의 없었어요."))
    return "동전 던지기보다 조금 나은 정도예요." if o.percent <= 55 else ""


def _rows(o: Outlook) -> list:
    return [Row(sym, c.up, c.down, f"오를 때는 평균 {c.gain:.0f}% 올랐고, 떨어질 때는 평균 {c.loss:.0f}% 떨어졌어요.",
                sym == o.answer) for sym, c in o.chances.items()]


def _why(o: Outlook) -> list:
    name = "QQQ" if o.answer == NOTHING else o.answer
    mine, qqq = o.chances[name], o.chances["QQQ"]
    where = "과 거의 같고" if abs(o.gap) < 0.05 else f"보다 {abs(o.gap):.1f}% {'높고' if o.gap > 0 else '낮고'}"
    shake = "많이 출렁여요" if o.shake_rank >= 2 / 3 else "잔잔해요" if o.shake_rank < 1 / 3 else "보통만큼 출렁여요"
    more = mine.up - mine.usual_up
    usual = "평소보다 많았어요" if more >= 3 else "평소보다 적었어요" if more <= -3 else "평소와 비슷했어요"
    lines = [f"QQQ 값이 지난 200일 평균{where}, 요즘 값이 {shake}. "
             f"이런 날에 산 {name}는 오른 적이 {usual}. (평소 100번 중 {mine.usual_up}번, 이런 날 {mine.up}번)"]
    if o.answer == NOTHING:
        half = "오른 날과 떨어진 날이 똑같았어요" if qqq.up == 50 else f"떨어진 날({qqq.down}번)이 오른 날({qqq.up}번)보다 많았어요"
        return lines + [f"오른 날이 더 많을 때만 추천해요. 그런데 가장 얌전한 QQQ도 {half}."]
    crash = f"한 달 만에 {BIG_DROP}% 넘게 뚝 떨어진 날"
    if o.answer == "QQQ":
        lines.append(f"QQQ는 셋 중 가장 얌전해요. {crash}이 100번 중 {qqq.big_drop}번이었어요.")
    else:
        lines.append(f"{name}가 오를 가능성({mine.up}%)은 QQQ({qqq.up}%)와 비슷한데, 오를 때 더 많이 올라요. "
                     f"대신 떨어질 때도 더 많이 떨어져요. {crash}은 100번 중 {mine.big_drop}번이었어요.")
    bigger = [c for sym, c in o.chances.items() if LEVERAGE[sym] > LEVERAGE[o.answer]]
    risky = [c for c in bigger if c.big_drop > RISK_LIMIT]
    if risky:
        lines.append(f"{'와 '.join(c.symbol for c in risky)}는 뚝 떨어진 날이 100번 중 "
                     f"{', '.join(f'{c.big_drop}번' for c in risky)}이나 돼서 뺐어요. ({RISK_LIMIT}번이 넘으면 빼요)")
    lines += [f"{c.symbol}는 " + ("오른 날이 더 많지 않아서 뺐어요." if c.up <= 50 else "이미 많이 갖고 있어서 뺐어요.")
              for c in bigger if c not in risky]
    return lines


def _step(x: Action) -> int:
    """'투매 확인 2차' → 2"""
    return int("".join(ch for ch in x.kind if ch.isdigit()))


def _saved_part(settings, res: EngineResult, x: Action) -> str:
    """그동안 모아 둔 돈에서 오늘 꺼낼 몫."""
    amount, reserve, n, unit = settings.dca_amount, settings.reserve_balance, _step(x), settings.currency
    if x.kind.startswith("투매 확인"):
        if n > 1:                                  # 쉬는 날이라 첫 번째를 건너뛰었어도 맞는 말로 적습니다.
            return "처음 모아 둔 돈의 3분의 1만"
        return (money(min(reserve / 3, res.tranche_cap_b * (amount or math.inf)), unit) if reserve else "3분의 1") + "만"
    if reserve:
        return money(reserve * x.fraction, unit) + "만"
    return {1: "3분의 1만", 2: "남은 돈의 절반만"}.get(n, "남은 돈을 모두")


def _todo(settings, res: EngineResult, final: Final, answer: str, open_kst: datetime) -> list:
    unit, amount, buy = settings.currency, settings.dca_amount, answer != NOTHING
    base = money(amount or (100 if money(1, unit).startswith("$") else 10000), unit)
    items = []
    for x in final.actions:
        if x.kind == "정기 적립":                  # 주·월 적립에서는 답을 새로 정하는 날에만 있습니다.
            items.append((f"이번에 넣을 돈 {base}" if amount else f"새로 살 돈이 {base} 있다면") + " → "
                         + (f"{answer} {base}어치 사기" if buy else "사지 말고 그대로 모아 두기"))
        elif x.kind.startswith(("투매 확인", "회복 확인")):
            if not buy:
                items.append("그동안 모아 둔 돈이 있다면 → 오늘은 쓰지 말고 그대로 두기")
                continue
            items.append(f"그동안 모아 둔 돈이 있다면 → {_saved_part(settings, res, x)} 꺼내서 {answer} 사기 "
                         f"(세 번 중 {ORDER_WORD[_step(x)]})")
            if x.kind.startswith("투매 확인") and _step(x) == 1:
                each = "하루에 넣는 돈" if res.frequency == DAILY else "한 번에 넣는 돈"
                items.append(f"단, 모아 둔 돈에서 꺼내는 돈은 {each}의 {res.tranche_cap_b:g}배까지만")
    if not items:
        return ["오늘 새로 살 것은 없어요."]
    if buy:
        items.append(f"사는 때 → {cal.fmt_md(open_kst.date())} 밤 {open_kst.hour % 12}시 {open_kst.minute}분, "
                     "미국 시장이 열릴 때(한국 시간)")
    return items


def _meaning(o: Outlook) -> str:
    result = "떨어진" if o.answer == NOTHING else "오른"
    times = TIMES_WORD.get(math.floor(o.percent / 10 + 0.5))
    feel = f" 열 번 중 {times} 번쯤 {result} 셈이에요." if times and o.percent > 55 else ""
    return (f"과거에서 오늘과 비슷했던 {o.days:,}일 가운데 한 달 뒤 값이 {result} 날이 {o.percent}%였다는 뜻이에요.{feel} "
            f"과거를 세어 본 숫자라서, 앞으로도 꼭 그렇게 되는 건 아니에요. {o.since}년 기록부터 달러 값으로 세었고, "
            "세금과 수수료는 계산에 넣지 않았어요. QLD와 TQQQ가 아직 없던 때는 QQQ 값으로 계산해서 채웠어요.")


def _prices(rel: Relationship) -> list:
    rows = []
    for sym in ETF_SYMBOLS:
        q = rel.quotes.get(sym)
        c = q.change_pct if q else None
        move = "" if c is None else "그대로예요" if abs(c) < 0.05 else f"{abs(c):.1f}% {'올랐어요' if c > 0 else '내렸어요'}"
        rows.append((sym, ABOUT[sym], f"${q.close:,.2f}" if q else "값을 받지 못했어요", move))
    return rows


def _notices(session: cal.SessionInfo, res: EngineResult, final: Final, o: Outlook, before: Outlook,
             stale: bool, next_judgment: date) -> list:
    b, out = res.bar, []
    repeat = bool(session.holiday and session.expected == b.d)
    if repeat:
        out.append(f"미국 시장이 쉬는 날({session.holiday})이라 새 값이 없어요. {cal.fmt_md(b.d)}에 정한 답을 다시 보내요."
                   + ("" if o.answer == NOTHING else " 지난 메일과 같은 내용이니 두 번 사지 마세요."))
    if stale:
        out.append(STALE_NOTICE)
    if final.period_view:
        out.append(f"이 답은 {cal.fmt_md(o.day)}에 정했어요. 다음에 새로 정하는 날은 {cal.fmt_md(next_judgment)}이에요.")
    if before.answer != o.answer and not repeat:
        out.append(f"지난번에는 ‘{_name(before.answer)}’이었는데, 오늘 바뀌었어요.")
    return out


# ── 한 장으로 모으기 ───────────────────────────────────────────────────────
def build_easy(settings, session: cal.SessionInfo, res: EngineResult, rel: Relationship, final: Final, o: Outlook,
               before: Outlook, stale: bool, open_kst: datetime, next_judgment: date) -> EasyMail:
    """o: 오늘의 답, before: 바로 전 거래일의 답, stale: 새 종가가 다 들어오지 않았는가."""
    return EasyMail(
        answer=o.answer, title=f"{_name(o.answer)} {o.percent}%", percent=o.percent,
        asof=f"{o.day.month}월 {o.day.day}일({cal.WEEKDAY_KO[o.day.weekday()]}) 미국 시장이 끝났을 때의 값으로 계산했어요.",
        summary=_summary(o), caution=_caution(o),
        method=f"과거에서 오늘과 가장 비슷했던 {o.days:,}일을 찾아, 그날 샀다면 한 달 뒤 어떻게 됐는지 세어 봤어요.",
        rows=_rows(o), why_title="왜 아무것도 추천하지 않아요?" if o.answer == NOTHING else f"왜 {o.answer}예요?", why=_why(o),
        todo=_todo(settings, res, final, o.answer, open_kst), meaning=_meaning(o), prices=_prices(rel),
        notices=_notices(session, res, final, o, before, stale, next_judgment))
