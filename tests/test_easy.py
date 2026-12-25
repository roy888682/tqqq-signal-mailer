"""쉬운 말 메일 시험: 답·%·이유·할 일이 센 숫자와 맞고 어려운 말이 섞이지 않는지 확인합니다."""
import unittest
from datetime import datetime

from helpers import hard_words, make_bars
from test_strategy import capitulation_specs
from tqqq_signal import market_calendar as cal
from tqqq_signal.analysis import Quote, Relationship
from tqqq_signal.chances import NOTHING, Chance, Outlook, _choose
from tqqq_signal.config import Settings
from tqqq_signal.easy import build_easy
from tqqq_signal.report import us_open_kst
from tqqq_signal.strategy import finalize, run_engine

DROP = {"disp": 90, "vxn": 46.8, "vxn_sma": 51.6, "rsi_d": 40}          # capitulation_specs 다음 날: 투매 확인 발동
WAIT = {"disp": 90, "vxn": 35, "vxn_sma": 36, "rsi_d": 40}

# (100번 중 오른 횟수, 10% 넘게 떨어진 횟수, 모두 더해 나눈 평균)
BUY_QQQ = ((55, 10, -0.1), (53, 28, -0.7), (50, 35, -1.3))              # 2026-12-24 의 숫자
BUY_QLD = ((63, 1, 1.1), (62, 9, 1.9), (60, 16, 2.7))
BUY_TQQQ = ((62, 0, 0.7), (61, 6, 1.2), (60, 13, 1.8))
BUY_NOTHING = ((48, 20, -1.4), (45, 36, -3.3), (43, 43, -5.2))


def look(numbers, skip=(), gap=-1.12, shake_rank=0.78, day=None):
    chances = {s: Chance(s, up, big, 5.03 * k, 6.47 * k, average, usual)
               for k, s, (up, big, average), usual in zip((1, 2, 3), ("QQQ", "QLD", "TQQQ"), numbers, (62, 60, 59))}
    return Outlook(day, _choose(chances, set(skip)), chances, 1000, 1999, gap, 28.5, shake_rank)


def easy(numbers=BUY_QQQ, specs=({"disp": 110},) * 5, before=None, frequency="daily", stale=False, now=None, skip=(),
         gap=-1.12, shake_rank=0.78, **settings):
    """센 숫자와 지표값을 직접 정해 그날의 쉬운 메일을 만듭니다."""
    res = run_engine(make_bars(list(specs)), frequency=frequency)
    d = res.bar.d
    session = cal.session_info(now(d) if now else datetime(d.year, d.month, d.day, 23, 0, tzinfo=cal.UTC))
    rel = Relationship({"QQQ": Quote("QQQ", d, 680.84, 0.53, {}, "시험", True),
                        "QLD": Quote("QLD", d, 77.81, -0.99, {}, "시험", True)}, d)
    o = look(numbers, skip, gap, shake_rank, res.period.judge_date)
    m = build_easy(Settings(frequency=frequency, **settings), session, res, rel, finalize(res), o, look(before or numbers, skip),
                   stale, us_open_kst(session.next_session), cal.next_trading_day(d))
    shown = " ".join([m.title, m.asof, m.summary, m.caution, m.method, m.why_title, m.meaning, m.footer, *m.why, *m.todo, *m.notices,
                      *(f"{x.symbol} {x.up} {x.down} {x.detail}" for x in m.rows), *(" ".join(row) for row in m.prices)])
    assert not hard_words(shown), (hard_words(shown), shown)
    return m


class AnswerTest(unittest.TestCase):
    def test_qqq(self):
        m = easy(BUY_QQQ)
        self.assertEqual((m.answer, m.title, m.percent), ("QQQ", "QQQ 추천 55%", 55))
        self.assertEqual(m.summary, "지금 QQQ를 사면 한 달 뒤 오를 가능성 55%, 떨어질 가능성 45%예요.")
        self.assertIn("번 돈이 거의 없었어요", m.caution)
        self.assertEqual([(x.symbol, x.up, x.down, x.picked) for x in m.rows],
                         [("QQQ", 55, 45, True), ("QLD", 53, 47, False), ("TQQQ", 50, 50, False)])
        self.assertEqual(m.rows[1].detail, "오를 때는 평균 10% 올랐고, 떨어질 때는 평균 13% 떨어졌어요.")
        self.assertEqual((m.why_title, len(m.why)), ("왜 QQQ예요?", 3))
        self.assertIn("200일 평균보다 1.1% 낮고, 요즘 값이 많이 출렁여요", m.why[0])
        self.assertIn("오른 적이 평소보다 적었어요. (평소 100번 중 62번, 이런 날 55번)", m.why[0])
        self.assertIn("10% 넘게 뚝 떨어진 날이 100번 중 10번", m.why[1])
        self.assertEqual(m.why[2], "QLD와 TQQQ는 뚝 떨어진 날이 100번 중 28번, 35번이나 돼서 뺐어요. (15번이 넘으면 빼요)")
        self.assertIn("1,000일 가운데 한 달 뒤 값이 오른 날이 55%였다는 뜻", m.meaning)
        self.assertNotIn("셈이에요", m.meaning)                              # 55%는 '열 번 중 여섯 번'이 아님

    def test_qld(self):
        m = easy(BUY_QLD, gap=11.8, shake_rank=0.45)
        self.assertEqual((m.title, m.caution, m.why_title), ("QLD 추천 62%", "", "왜 QLD예요?"))
        self.assertIn("11.8% 높고, 요즘 값이 보통만큼 출렁여요. 이런 날에 산 QLD는 오른 적이 평소와 비슷했어요", m.why[0])
        self.assertIn("QLD가 오를 가능성(62%)은 QQQ(63%)와 비슷한데, 오를 때 더 많이 올라요. 대신 떨어질 때도", m.why[1])
        self.assertIn("100번 중 9번이었어요", m.why[1])
        self.assertEqual(m.why[2:], ["TQQQ는 뚝 떨어진 날이 100번 중 16번이나 돼서 뺐어요. (15번이 넘으면 빼요)"])
        self.assertIn("열 번 중 여섯 번쯤 오른 셈이에요", m.meaning)

    def test_tqqq(self):
        m = easy(BUY_TQQQ, gap=0.01, shake_rank=0.1)
        self.assertEqual((m.title, len(m.why)), ("TQQQ 추천 60%", 2))
        self.assertIn("200일 평균과 거의 같고, 요즘 값이 잔잔해요", m.why[0])
        self.assertEqual([x.picked for x in m.rows], [False, False, True])

    def test_nothing(self):
        m = easy(BUY_NOTHING)
        self.assertEqual((m.answer, m.title, m.percent), (NOTHING, "아무것도 추천하지 않음 52%", 52))
        self.assertIn("가장 얌전한 QQQ도 한 달 뒤 떨어질 가능성이 52%예요", m.summary)
        self.assertIn("거의 반반", m.caution)
        self.assertEqual(m.why_title, "왜 아무것도 추천하지 않아요?")
        self.assertIn("떨어진 날(52번)이 오른 날(48번)보다 많았어요", m.why[1])
        self.assertIn("한 달 뒤 값이 떨어진 날이 52%", m.meaning)
        self.assertFalse(any(x.picked for x in m.rows))
        self.assertEqual(m.todo, ["새로 살 돈이 10,000원 있다면 → 사지 말고 그대로 모아 두기"])
        half = easy(((50, 5, 0.1), (49, 9, 0.1), (48, 9, 0.1)))
        self.assertEqual(half.title, "아무것도 추천하지 않음 50%")
        self.assertIn("오른 날과 떨어진 날이 똑같았어요", half.why[1])
        sure = easy(((25, 30, -6.0), (22, 40, -9.0), (20, 50, -12.0)))         # 확실히 나쁜 날에는 '반반'이라고 하지 않음
        self.assertEqual((sure.title, sure.caution), ("아무것도 추천하지 않음 75%", ""))
        self.assertIn("열 번 중 여덟 번쯤 떨어진 셈이에요", sure.meaning)

    def test_caution_follows_the_average(self):
        def caution(up, average):
            return easy(((up, 5, average), (50, 20, 0.0), (50, 30, 0.0))).caution
        self.assertIn("오히려 돈이 줄었어요", caution(55, -0.5))
        self.assertIn("번 돈이 거의 없었어요", caution(62, 0.24))
        self.assertEqual(caution(55, 0.25), "동전 던지기보다 조금 나은 정도예요.")
        self.assertEqual(caution(56, 0.25), "")

    def test_reasons_for_leaving_out_the_bigger_ones(self):
        m = easy(BUY_TQQQ, skip=("TQQQ",))
        self.assertEqual((m.answer, m.why[-1]), ("QLD", "TQQQ는 이미 많이 갖고 있어서 뺐어요."))
        m = easy(((52, 5, 0.5), (51, 9, 0.6), (50, 14, 0.7)))
        self.assertEqual((m.answer, m.why[-1]), ("QLD", "TQQQ는 오른 날이 더 많지 않아서 뺐어요."))


class TodoTest(unittest.TestCase):
    def test_new_money(self):
        m = easy(BUY_QLD)
        self.assertEqual(m.todo[0], "새로 살 돈이 10,000원 있다면 → QLD 10,000원어치 사기")
        self.assertRegex(m.todo[1], r"^사는 때 → \d+/\d+\(.\) 밤 11시 30분, 미국 시장이 열릴 때\(한국 시간\)$")
        self.assertEqual(easy(BUY_QLD, dca_amount=300000.0).todo[0], "이번에 넣을 돈 300,000원 → QLD 300,000원어치 사기")
        self.assertIn("$100", easy(BUY_QLD, currency="USD").todo[0])

    def test_saved_money_follows_todays_answer(self):
        m = easy(BUY_QQQ, capitulation_specs() + [DROP])
        self.assertEqual(m.todo[1], "그동안 모아 둔 돈이 있다면 → 3분의 1만 꺼내서 QQQ 사기 (세 번 중 첫 번째)")
        self.assertIn("하루에 넣는 돈의 15배까지만", m.todo[2])
        second = easy(BUY_QLD, capitulation_specs() + [DROP] + [WAIT] * 20)
        self.assertEqual(second.todo[1], "그동안 모아 둔 돈이 있다면 → 처음 모아 둔 돈의 3분의 1만 꺼내서 QLD 사기 (세 번 중 두 번째)")
        self.assertEqual(len(second.todo), 3)
        nothing = easy(BUY_NOTHING, capitulation_specs() + [DROP])
        self.assertEqual(nothing.todo[1:], ["그동안 모아 둔 돈이 있다면 → 오늘은 쓰지 말고 그대로 두기"])

    def test_saved_amount_respects_the_limit(self):
        m = easy(specs=capitulation_specs() + [DROP], dca_amount=20000.0, reserve_balance=1200000.0)
        self.assertIn("300,000원만 꺼내서", m.todo[1])                    # 1/3 은 40만 원이지만 하루 2만 원의 15배까지
        self.assertIn("400,000원만 꺼내서", easy(specs=capitulation_specs() + [DROP], reserve_balance=1200000.0).todo[1])

    def test_buying_back_after_recovery(self):
        off, on = {"disp": 95, "rsi_w": 45}, {"disp": 104, "rsi_w": 61, "vxn": 19}
        self.assertIn("3분의 1만 꺼내서 QLD 사기 (세 번 중 첫 번째)", easy(BUY_QLD, [off] * 3 + [on]).todo[1])
        self.assertIn("400,000원만 꺼내서", easy(BUY_QLD, [off] * 3 + [on], reserve_balance=1200000.0).todo[1])
        self.assertIn("남은 돈의 절반만 꺼내서", easy(BUY_QLD, [off] * 3 + [on] * 5).todo[1])
        self.assertIn("남은 돈을 모두 꺼내서 QLD 사기 (세 번 중 세 번째)", easy(BUY_QLD, [off] * 3 + [on] * 10).todo[1])


class NoticeTest(unittest.TestCase):
    def test_tells_when_the_answer_changed(self):
        self.assertEqual(easy(BUY_QLD, before=BUY_NOTHING).notices, ["지난번에는 ‘아무것도 추천하지 않음’이었는데, 오늘 바뀌었어요."])
        self.assertEqual(easy(BUY_NOTHING, before=BUY_TQQQ).notices, ["지난번에는 ‘TQQQ 추천’이었는데, 오늘 바뀌었어요."])
        self.assertEqual(easy(BUY_QLD).notices, [])

    def test_holiday_repeats_the_answer(self):
        def day_after_mlk(_):
            return datetime(2024, 1, 16, 8, 0, tzinfo=cal.KST)            # 1/15(월)은 미국 휴장
        m = easy(now=day_after_mlk, before=BUY_NOTHING)                   # 데이터는 1/12(금)까지
        self.assertEqual(len(m.notices), 1)                              # '바뀌었어요'는 이미 지난 메일에서 알림
        self.assertIn("미국 시장이 쉬는 날(", m.notices[0])
        self.assertIn("1/12(금)에 정한 답을 다시 보내요", m.notices[0])
        self.assertIn("두 번 사지 마세요", m.notices[0])
        self.assertNotIn("두 번 사지", easy(BUY_NOTHING, now=day_after_mlk).notices[0])

    def test_missing_values_are_told(self):
        m = easy(stale=True)
        self.assertIn("지난 값으로 계산한 부분", m.notices[0])
        self.assertEqual(m.prices[2], ("TQQQ", "하루에 QQQ의 3배로 오르내려요", "값을 받지 못했어요", ""))
        self.assertEqual([row[3] for row in m.prices[:2]], ["0.5% 올랐어요", "1.0% 내렸어요"])

    def test_weekly(self):
        week = [{"disp": 110, "rsi_d": 55}] * 5
        m = easy(BUY_QLD, week, frequency="weekly")                      # 1/12(금) 판정일
        self.assertEqual((m.notices, len(m.todo)), ([], 2))
        self.assertIn("1월 12일(금)", m.asof)
        m = easy(BUY_QLD, week + week[:2], frequency="weekly")
        self.assertEqual(m.todo, ["오늘 새로 살 것은 없어요."])
        self.assertIn("1/12(금)에 정했어요", m.notices[0])
        self.assertIn("1월 12일(금)", m.asof)                              # 답을 정한 날의 값이라고 알림


if __name__ == "__main__":
    unittest.main()
