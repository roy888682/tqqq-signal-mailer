import math
import unittest

from tqqq_signal import indicators as ind


def naive_wilder_rsi(values, n=14):
    """비교용: 정의를 그대로 따라 한 단계씩 계산."""
    out = [None] * len(values)
    if len(values) <= n:
        return out
    ups = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    downs = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    ag, al = sum(ups[:n]) / n, sum(downs[:n]) / n
    for i in range(n, len(values)):
        if i > n:
            ag = (ag * (n - 1) + ups[i - 1]) / n
            al = (al * (n - 1) + downs[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def lcg_series(n, seed=7):
    x, out, price = seed, [], 100.0
    for _ in range(n):
        x = (1103515245 * x + 12345) % (2 ** 31)
        price *= 1 + ((x / 2 ** 31) - 0.5) * 0.06
        out.append(price)
    return out


class IndicatorTest(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(ind.sma([1, 2, 3, 4, 5], 3), [None, None, 2.0, 3.0, 4.0])
        self.assertEqual(ind.sma([5.0], 1), [5.0])

    def test_rsi_extremes(self):
        up = [float(i) for i in range(1, 40)]
        self.assertEqual(ind.wilder_rsi(up)[-1], 100.0)
        self.assertEqual(ind.wilder_rsi(list(reversed(up)))[-1], 0.0)
        self.assertEqual(ind.wilder_rsi([10.0] * 30)[-1], 50.0)
        self.assertEqual(ind.wilder_rsi([1.0] * 14), [None] * 14)

    def test_rsi_alternating_is_50(self):
        series = [100.0 + (1 if i % 2 else 0) for i in range(200)]
        self.assertAlmostEqual(ind.wilder_rsi(series)[-1], 50.0, delta=2.0)

    def test_rsi_matches_naive(self):
        series = lcg_series(400)
        fast, slow = ind.wilder_rsi(series), naive_wilder_rsi(series)
        self.assertEqual(fast[:14], [None] * 14)
        for a, b in zip(fast[14:], slow[14:]):
            self.assertAlmostEqual(a, b, places=9)
        self.assertTrue(all(0 <= v <= 100 for v in fast[14:]))

    def test_window_median(self):
        vals = [None, 1.0, 5.0, 3.0, 100.0]
        self.assertEqual(ind.window_median(vals, -10, 4), (3.0, 3))
        self.assertEqual(ind.window_median(vals, 0, 1), (None, 0))

    def test_realized_vol(self):
        flat = [100.0 * math.exp(0.001 * i) for i in range(30)]
        self.assertAlmostEqual(ind.realized_vol(flat, 20), 0.0, places=6)
        self.assertIsNone(ind.realized_vol(flat[:10], 20))
        alt = [100.0 * (1.01 if i % 2 else 1.0) for i in range(30)]
        self.assertGreater(ind.realized_vol(alt, 20), 10.0)

    def test_rolling_vol(self):
        closes = [100.0 + 5 * math.sin(i) + 0.3 * i for i in range(40)]
        vols = ind.rolling_vol(closes, 20)
        self.assertEqual((len(vols), vols[19]), (40, None))
        for i in (20, 31, 39):                                    # 그날까지만 잘라 계산한 값과 같아야 함
            self.assertAlmostEqual(vols[i], ind.realized_vol(closes[:i + 1], 20))


if __name__ == "__main__":
    unittest.main()
