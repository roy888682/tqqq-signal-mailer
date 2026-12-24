"""쉬운 말 메일 시험: 답·%·신호등·할 일이 규칙과 맞고 어려운 말이 섞이지 않는지 확인합니다."""
import unittest
from datetime import date, datetime

from helpers import hard_words, make_bars, trading_days
from test_strategy import capitulation_specs
from tqqq_signal import market_calendar as cal
from tqqq_signal.analysis import Quote, Relationship
from tqqq_signal.config import Settings
from tqqq_signal.easy import GREEN, NOTHING, RED, YELLOW, build_easy, sureness
from tqqq_signal.report import us_open_kst
from tqqq_signal.strategy import ON, Snapshot, finalize, run_engine

DROP = {"disp": 90, "vxn": 46.8, "vxn_sma": 51.6, "rsi_d": 40}          # capitulation_specs 다음 날: 투매 확인 발동


def easy(specs, frequency="daily", cap_over=False, warnings=(), now=None, **settings):
    """지표값을 직접 정해 규칙을 돌리고, 그날의 쉬운 메일을 만듭니다."""
    res = run_engine(make_bars(specs), frequency=frequency)
    d = res.bar.d
    session = cal.session_info(now(d) if now else datetime(d.year, d.month, d.day, 23, 0, tzinfo=cal.UTC))
    rel = Relationship({"QQQ": Quote("QQQ", d, 680.84, 0.53, {}, "시험", True),
                        "QLD": Quote("QLD", d, 77.81, -0.99, {}, "시험", True)}, d)
    m = build_easy(Settings(frequency=frequency, **settings), session, res, rel, finalize(res, cap_over=cap_over),
                   list(warnings), us_open_kst(session.next_session), cal.next_trading_day(d))
    shown = " ".join([m.title, m.asof, m.summary, m.rule, m.meaning, m.footer, *m.change, *m.todo, *m.notices,
                      *(f"{x.name} {x.color} {x.text}" for x in m.lights), *(" ".join(row) for row in m.prices)])
    assert not hard_words(shown), (hard_words(shown), shown)
    return m


def colors(m):
    return [x.color for x in m.lights]


def main_reason(m):
    return [x.name for x in m.lights if x.main]


class SurenessTest(unittest.TestCase):
    def snaps(self, rows):
        days = trading_days(date(2020, 1, 2), len(rows))
        return [Snapshot(d, ON, disp, 50.0, 55.0, 19.0, 0.5, "QLD", pick, hold, tags)
                for d, (pick, disp, hold, tags) in zip(days, rows)]

    def test_uses_the_most_similar_days(self):
        calm = [("QLD", 105.0, False, [])] * 150                         # 일주일 뒤에도 늘 QLD
        jumpy = ([("QLD", 125.0, False, [])] * 5 + [("TQQQ", 110.0, False, [])] * 5) * 20     # 일주일 뒤 늘 TQQQ
        like_calm = sureness(self.snaps(calm + jumpy + [("QLD", 105.0, False, [])]))
        like_jumpy = sureness(self.snaps(calm + jumpy + [("QLD", 125.0, False, [])]))
        self.assertEqual((like_calm.percent, like_calm.same, like_calm.days), (99, 100, 100))   # 100% 라고 하지 않음
        self.assertEqual((like_jumpy.percent, like_jumpy.same), (1, 0))

    def test_counts_only_days_whose_result_is_known(self):
        row = ("QLD", 105.0, False, [])
        self.assertIsNone(sureness(self.snaps([row] * 35)))              # 결과를 아는 비슷한 날이 29일뿐
        self.assertEqual(sureness(self.snaps([row] * 36)).days, 30)

    def test_one_day_buying_counts_as_waiting(self):
        wait = ("QQQ", 90.0, True, [])
        rows = [wait] * 40 + [("QQQ", 90.0, False, ["발동", "1차 투입"])] + [wait] * 40
        sure = sureness(self.snaps(rows))
        self.assertEqual((sure.same, sure.days), (75, 75))


class AnswerTest(unittest.TestCase):
    def test_tqqq(self):
        m = easy([{"disp": 110, "vxn": 15}] * 60)
        self.assertEqual((m.answer, m.title, m.summary), ("TQQQ", "TQQQ 추천 99%", "TQQQ만 사는 날이에요."))
        self.assertEqual((colors(m), main_reason(m)), ([GREEN] * 3, []))
        self.assertEqual(m.todo[0], "새로 살 돈이 10,000원 있다면 → TQQQ 10,000원어치 사기")
        self.assertTrue(m.todo[1].startswith("사는 때 → "))
        self.assertEqual(m.change[0], "언제 멈춰요?")
        self.assertIn("99%로 적었어요", m.meaning)

    def test_qld_with_and_without_tqqq(self):
        m = easy([{"disp": 110, "vxn": 19}] * 3)
        self.assertEqual((m.answer, m.summary), ("QLD", "QLD와 TQQQ를 반반 사는 날이에요."))
        self.assertEqual((m.title, m.percent), ("QLD 추천", None))        # 지난날이 모자라면 % 를 적지 않음
        self.assertEqual((colors(m), main_reason(m)), ([GREEN, GREEN, YELLOW], ["흔들림"]))
        self.assertIn("QLD 5,000원어치, TQQQ 5,000원어치 사기", m.todo[0])
        m = easy([{"disp": 110, "vxn": 22}] * 3)
        self.assertEqual((m.answer, m.summary), ("QLD", "QLD만 사는 날이에요."))
        self.assertIn("TQQQ는 사지 않고", m.rule)

    def test_qqq_when_shaky_or_too_high(self):
        m = easy([{"disp": 110, "vxn": 30}] * 3)
        self.assertEqual((m.answer, m.summary, main_reason(m)), ("QQQ", "QQQ만 사는 날이에요.", ["흔들림"]))
        self.assertIn("많이 흔들릴 때", m.rule)
        m = easy([{"disp": 126, "vxn": 15}] * 3)
        self.assertEqual((m.answer, m.summary), ("QQQ", "QQQ를 많이, TQQQ를 조금 사는 날이에요."))
        self.assertEqual((colors(m), main_reason(m)), ([YELLOW, GREEN, GREEN], ["방향"]))
        self.assertIn("QQQ 7,500원어치, TQQQ 2,500원어치 사기", m.todo[0])
        self.assertIn("너무 많이 오른 뒤", m.rule)
        m = easy([{"disp": 110, "vxn": 15, "rsi_d": 76}] * 3)
        self.assertEqual((m.answer, colors(m), main_reason(m)), ("QQQ", [GREEN, YELLOW, GREEN], ["속도"]))

    def test_nothing_when_direction_is_red(self):
        m = easy([{"disp": 95, "rsi_w": 45}] * 60)
        self.assertEqual((m.answer, m.title), (NOTHING, "아무것도 추천하지 않음 99%"))
        self.assertEqual((m.lights[0].color, main_reason(m)), (RED, ["방향"]))
        self.assertEqual(m.todo, ["새로 살 돈이 10,000원 있다면 → 사지 말고 그대로 모아 두기"])
        self.assertEqual(m.change[0], "그럼 언제 사요?")
        self.assertIn("8.4%) 오르고, 오르는 힘도 세지면", m.change[1])      # 95 → 103

    def test_nothing_while_falling_fast(self):
        m = easy([{"disp": 110}] * 3 + [{"disp": 110, "rsi_d": 25}])
        self.assertEqual((m.answer, m.lights[1].color, main_reason(m)), (NOTHING, RED, ["속도"]))
        self.assertEqual(m.summary, "값이 너무 빨리 떨어지고 있어요. 지금은 사지 말고 기다리는 날이에요.")
        self.assertIn("지난번에는 ‘TQQQ 추천’이었는데, 오늘 바뀌었어요.", m.notices)
        m = easy([{"disp": 110, "vxn": 19}] * 3 + [{"disp": 110, "vxn": 19, "rsi_d": 25}])
        self.assertEqual((m.answer, m.summary), ("QLD", "QLD를 사고, 나머지 돈은 모아 두는 날이에요."))
        self.assertIn("QLD 5,000원어치 사기, 5,000원은 모아 두기", m.todo[0])


class SavedMoneyTest(unittest.TestCase):
    def test_first_of_three_buys(self):
        m = easy(capitulation_specs() + [DROP])
        self.assertEqual((m.answer, m.title, m.sureness), ("TQQQ", "TQQQ 추천 33%", None))
        self.assertIn("모아 둔 돈의 3분의 1로 TQQQ를 사는 날", m.summary)
        self.assertEqual(m.todo[0], "그동안 모아 둔 돈 → 3분의 1만 꺼내서 TQQQ 사기 (세 번 중 첫 번째)")
        self.assertIn("하루에 넣는 돈의 15배까지만", m.todo[1])
        self.assertIn("사지 말고 그대로 모아 두기", m.todo[2])             # 새 돈은 계속 모음
        self.assertIn("100원 중 33원", m.meaning)
        self.assertEqual((m.change[0], main_reason(m)), ("새 돈으로는 언제 사요?", ["흔들림"]))
        self.assertEqual(easy(capitulation_specs(peak=51.0, base=30.0) + [
            {"disp": 90, "vxn": 39.7, "vxn_sma": 43.8, "rsi_d": 40}]).title, "QQQ 추천 33%")

    def test_amount_respects_the_limit(self):
        m = easy(capitulation_specs() + [DROP], dca_amount=20000.0, reserve_balance=1200000.0)
        self.assertIn("300,000원만 꺼내서", m.todo[0])                    # 1/3 은 40만 원이지만 하루 2만 원의 15배까지
        m = easy(capitulation_specs() + [DROP], reserve_balance=1200000.0)
        self.assertIn("400,000원만 꺼내서", m.todo[0])

    def test_second_buy_uses_the_same_amount(self):
        m = easy(capitulation_specs() + [DROP] + [{"disp": 90, "vxn": 35, "vxn_sma": 36, "rsi_d": 40}] * 20)
        self.assertEqual(m.title, "TQQQ 추천 33%")
        self.assertIn("첫 번째 때와 같은 금액만 꺼내서 TQQQ 사기 (세 번 중 두 번째)", m.todo[0])

    def test_too_much_tqqq_already(self):
        m = easy(capitulation_specs() + [DROP], cap_over=True)
        self.assertEqual((m.title, m.summary), ("아무것도 추천하지 않음", "지금은 사지 말고 기다리는 날이에요."))
        self.assertIn("쓰지 말고 그대로 두기 (TQQQ를 이미 많이 갖고 있어서)", m.todo[0])
        m = easy([{"disp": 110}] * 3, cap_over=True)
        self.assertEqual((m.answer, m.summary), ("QQQ", "QQQ만 사는 날이에요."))
        self.assertIn("TQQQ를 이미 많이 갖고 있어서", m.rule)

    def test_buying_back_after_recovery(self):
        off, on = {"disp": 95, "rsi_w": 45}, {"disp": 104, "rsi_w": 61, "vxn": 19}
        self.assertIn("3분의 1을 꺼내서 위와 똑같이 사기", easy([off] * 3 + [on]).todo[1])
        self.assertIn("400,000원만 꺼내서 위와", easy([off] * 3 + [on], reserve_balance=1200000.0).todo[1])
        self.assertIn("남은 돈의 절반을 꺼내서", easy([off] * 3 + [on] * 5).todo[1])
        self.assertIn("(단, TQQQ 살 돈은 그대로 두기)", easy([off] * 3 + [dict(on, rsi_d=25)]).todo[1])


class NoticeTest(unittest.TestCase):
    def test_holiday_repeats_the_answer(self):
        def day_after_mlk(_):
            return datetime(2024, 1, 16, 8, 0, tzinfo=cal.KST)            # 1/15(월)은 미국 휴장
        m = easy([{"disp": 110}] * 5, now=day_after_mlk)                  # 데이터는 1/12(금)까지
        self.assertIn("미국 시장이 쉬는 날(", m.notices[0])
        self.assertIn("1/12(금)에 정한 답을 다시 보내요", m.notices[0])
        self.assertIn("두 번 사지 마세요", m.notices[0])
        self.assertNotIn("두 번 사지", easy([{"disp": 95}] * 5, now=day_after_mlk).notices[0])

    def test_missing_values_are_told(self):
        m = easy([{"disp": 110}] * 3, warnings=["데이터 지연: …"])
        self.assertIn("지난 값으로 계산한 부분", m.notices[0])
        self.assertEqual(m.prices[2], ("TQQQ", "하루에 QQQ의 3배로 오르내려요", "값을 받지 못했어요", ""))
        self.assertEqual([row[3] for row in m.prices[:2]], ["0.5% 올랐어요", "1.0% 내렸어요"])

    def test_weekly_words(self):
        week = [{"disp": 110, "rsi_d": 55}] * 5
        m = easy(week, frequency="weekly")
        self.assertEqual((m.summary, len(m.todo)), ("TQQQ만 사는 주예요.", 1))
        self.assertIn("값이 조금 내려오는 날까지 기다렸다가", m.todo[0])
        m = easy(week + week[:2], frequency="weekly")
        self.assertEqual(m.todo, ["오늘 새로 살 것은 없어요."])
        self.assertIn("1/12(금)에 정했어요", m.notices[0])
        m = easy(week + week[:1] + [{"disp": 110, "rsi_d": 40}], frequency="weekly")
        self.assertEqual(m.todo[0], "지난번에 미뤄 둔 TQQQ 살 돈 → 이제 TQQQ 사기")

    def test_direction_above_average_but_not_yet(self):
        m = easy([{"disp": 95, "rsi_w": 45}] * 3 + [{"disp": 101, "rsi_w": 50}])
        self.assertEqual((m.answer, m.lights[0].color), (NOTHING, RED))
        self.assertIn("1.0% 높아요. 조금 좋아졌지만", m.lights[0].text)
        m = easy([{"disp": 95, "rsi_w": 45}] * 3 + [{"disp": 105, "rsi_w": 50}])
        self.assertIn("높은 값을 두 달쯤 지키거나", m.change[1])
        m = easy([{"disp": 95, "rsi_w": 45}] * 3 + [{"disp": 101, "rsi_w": 65}])
        self.assertIn("오르면, 그때 사요.", m.change[1])                    # 오르는 힘은 이미 충분


if __name__ == "__main__":
    unittest.main()
