"""'지금 사면?' 계산 시험: 비슷한 날을 제대로 골라 세는지, 앞날을 미리 보지 않는지, 숫자대로 답을 고르는지."""
import math
import unittest
from datetime import date

from helpers import trading_days
from tqqq_signal.chances import MONTH, NOTHING, Chance, History, _choose, _times, outlook, read_history
from tqqq_signal.data_sources import DataError, Series

CALM, SHAKY = (110.0, math.log(12)), (90.0, math.log(40))


def history(blocks, today=CALM):
    """blocks: (며칠, 그날 모습, 하루에 몇 배) 목록. 세 종목이 모두 같은 길을 갑니다."""
    looks, path = [], [1.0]
    for days, look, times in blocks:
        for _ in range(days):
            looks.append(look)
            path.append(path[-1] * times)
    looks.append(today)
    return History(trading_days(date(2020, 1, 2), len(looks)), looks, {s: path for s in ("QQQ", "QLD", "TQQQ")})


class CountTest(unittest.TestCase):
    ups_then_downs = [(300, CALM, 1.002), (300, SHAKY, 0.998), (100, CALM, 1.002)]

    def test_counts_only_days_that_look_like_today(self):
        # 결과를 아는 날 680일의 절반(340일)을 셉니다. 잔잔한 날은 300 + 80일이고 그중 앞쪽 340일이 뽑힙니다.
        o = outlook(history(self.ups_then_downs, today=CALM))
        self.assertEqual((o.days, o.chances["QQQ"].up, o.chances["QQQ"].down), (340, 97, 3))     # 330일 오름
        # 출렁이는 날은 300일뿐이라 40일은 잔잔한 날에서 채워집니다. 끝쪽 10일은 다음 오름세를 만나 올랐습니다.
        o = outlook(history(self.ups_then_downs, today=SHAKY))
        self.assertEqual((o.chances["QQQ"].up, o.chances["QQQ"].down), (15, 85))                  # 50일 오름
        self.assertEqual((o.answer, o.percent), (NOTHING, 85))
        self.assertEqual((o.gap, round(o.shake, 6)), (-10.0, 40.0))     # 200일 평균보다 10% 낮고, 한 해 40% 만큼 출렁임
        self.assertAlmostEqual(o.shake_rank, 380 / 680)                 # 380일은 오늘보다 잔잔했음

    def test_gain_loss_and_big_drop(self):
        falls = [(300, CALM, 1.002), (400, SHAKY, 0.99)]
        c = outlook(history(falls, today=SHAKY)).chances["QQQ"]
        self.assertEqual((c.up, c.big_drop), (1, 100))                # 한 번도 안 올랐어도 0% 라고 하지 않음
        self.assertAlmostEqual(c.loss, (1 - 0.99 ** MONTH) * 100)
        c = outlook(history([(500, CALM, 1.001)])).chances["QQQ"]
        self.assertEqual((c.up, c.big_drop, c.loss), (99, 0, 0.0))    # 늘 올랐어도 100% 라고 하지 않음
        self.assertAlmostEqual(c.gain, (1.001 ** MONTH - 1) * 100)
        self.assertAlmostEqual(c.average, c.gain)

    def test_unchanged_price_is_not_a_rise(self):
        h = history([(500, CALM, 1.0)])
        h.worth["QQQ"] = [1.0 + (i % 2) * 2.3e-16 for i in range(501)]        # 값은 그대로인데 계산 찌꺼기만 있음
        c = outlook(h).chances["QQQ"]
        self.assertEqual((c.up, c.usual_up, c.big_drop), (1, 0, 0))

    def test_never_uses_days_after_today(self):
        full = history([(250, CALM, 1.002), (250, SHAKY, 0.997), (250, CALM, 1.001), (250, SHAKY, 0.99)])
        for i in (420, 600, 777):
            known = History(full.dates[:i + 1], full.looks[:i + 1], {s: w[:i + 1] for s, w in full.worth.items()})
            self.assertEqual(outlook(full, full.dates[i]), outlook(known))
            self.assertEqual(outlook(known).day, full.dates[i])

    def test_rounds_the_way_children_learn(self):
        self.assertEqual([_times(n, 1000) for n in (504, 505, 515, 525)], [50, 51, 52, 53])         # 0.5 는 언제나 올림

    def test_too_short_history_is_an_error(self):
        with self.assertRaises(DataError):
            outlook(history([(215, CALM, 1.001)]))


class HistoryTest(unittest.TestCase):
    def test_fills_days_before_the_etf_existed(self):
        days = trading_days(date(2009, 1, 2), 6)
        qqq = Series("QQQ", "시험", days, [100.0, 102.0, 101.0, 104.0, 104.0, 100.0])
        tqqq = Series("TQQQ", "시험", days[3:], [50.0, 50.5, 44.0], [49.0, 50.0, 44.0])       # 배당을 넣은 값을 씀
        worth = read_history({"QQQ": qqq, "QLD": Series("QLD", "시험", days, qqq.closes), "TQQQ": tqqq}).worth
        moves = [b / a - 1 for a, b in zip(worth["TQQQ"], worth["TQQQ"][1:])]
        cost = (2 * 3.0 + 0.95) / 100 / 252
        for got, want in zip(moves, (3 * 0.02 - cost, 3 * (101 / 102 - 1) - cost, 3 * (104 / 101 - 1) - cost, 50 / 49 - 1, 44 / 50 - 1)):
            self.assertAlmostEqual(got, want)
        self.assertAlmostEqual(worth["QQQ"][-1], 1.0)
        self.assertAlmostEqual(worth["QLD"][1], 1.02)                 # 실제 값이 있으면 그대로

    def test_looks(self):
        days = trading_days(date(2020, 1, 2), 230)
        s = Series("QQQ", "시험", days, [100.0 * 1.01 ** (i % 2) for i in range(230)])
        looks = read_history({"QQQ": s, "QLD": Series("QLD", "시험", days, s.closes), "TQQQ": Series("TQQQ", "시험", days, s.closes)}).looks
        self.assertEqual((looks[198], looks[199] is None), (None, False))
        self.assertAlmostEqual(looks[199][0], 101 / 100.5 * 100)      # 종가 ÷ 200일 평균
        self.assertAlmostEqual(math.exp(looks[229][1]), math.log(1.01) * math.sqrt(252) * 100)     # 최근 20일 흔들림


class ChooseTest(unittest.TestCase):
    def pick(self, qqq, qld, tqqq, skip=()):
        rows = zip(("QQQ", "QLD", "TQQQ"), (qqq, qld, tqqq))
        return _choose({s: Chance(s, up, big, 5.0, 5.0, 1.0, 60) for s, (up, big) in rows}, set(skip))

    def test_rule(self):
        self.assertEqual(self.pick((55, 10), (53, 28), (50, 35)), "QQQ")           # 2026-12-24 의 숫자
        self.assertEqual(self.pick((63, 1), (62, 9), (60, 16)), "QLD")
        self.assertEqual(self.pick((62, 0), (61, 6), (60, 13)), "TQQQ")
        self.assertEqual(self.pick((62, 0), (61, 15), (60, 16)), "QLD")            # 15번까지는 괜찮음
        self.assertEqual(self.pick((55, 0), (51, 5), (50, 10)), "QLD")             # 반반이면 고르지 않음
        self.assertEqual(self.pick((51, 25), (49, 40), (47, 45)), "QQQ")           # QQQ 는 오른 날이 더 많기만 하면 됨

    def test_nothing_when_qqq_did_not_rise_more_often(self):
        self.assertEqual(self.pick((50, 5), (50, 5), (50, 5)), NOTHING)
        self.assertEqual(self.pick((48, 20), (45, 36), (43, 43)), NOTHING)

    def test_skips_what_you_already_hold_too_much_of(self):
        self.assertEqual(self.pick((62, 0), (61, 6), (60, 13), skip=("TQQQ",)), "QLD")


if __name__ == "__main__":
    unittest.main()
