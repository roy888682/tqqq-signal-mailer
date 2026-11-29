import json
import unittest
from datetime import date

from helpers import FakeGetter, synthetic_prices, trading_days
from tqqq_signal.data_sources import (DataError, Series, load_market_data, merge_newer, parse_cboe_csv,
                                      parse_fred_csv, parse_nasdaq_history, parse_yahoo_chart)


class ParserTest(unittest.TestCase):
    def test_yahoo(self):
        payload = json.dumps({"chart": {"result": [{
            "timestamp": [1795530600, 1795617000, 1795617060, 1795703400],
            "indicators": {"quote": [{"close": [100.0, None, 101.5, 102.0]}],
                           "adjclose": [{"adjclose": [99.0, None, 100.5, 101.0]}]}}], "error": None}}).encode()
        s = parse_yahoo_chart(payload, "QQQ")
        self.assertEqual(len(s), 3)
        self.assertEqual(s.closes, [100.0, 101.5, 102.0])        # None 건너뜀, 같은 날짜는 나중 값
        self.assertEqual(s.adjusted, [99.0, 100.5, 101.0])
        self.assertEqual(s.source, "Yahoo Finance")

    def test_yahoo_error(self):
        payload = json.dumps({"chart": {"result": None, "error": {"code": "Not Found"}}}).encode()
        with self.assertRaises(DataError):
            parse_yahoo_chart(payload, "XXX")

    def test_nasdaq(self):
        payload = json.dumps({"data": {"tradesTable": {"rows": [
            {"date": "11/25/2026", "close": "$1,633.93"}, {"date": "11/24/2026", "close": "638.10"},
            {"date": "bad", "close": "1"}]}}}).encode()
        s = parse_nasdaq_history(payload, "QQQ")
        self.assertEqual(s.dates, [date(2026, 11, 24), date(2026, 11, 25)])
        self.assertEqual(s.closes, [638.10, 1633.93])
        with self.assertRaises(DataError):
            parse_nasdaq_history(b'{"data": {"tradesTable": {"rows": null}}}', "QQQ")

    def test_cboe_and_fred(self):
        cboe = b"DATE,OPEN,HIGH,LOW,CLOSE\n11/24/2026,39.1,39.3,36.3,36.420000\n11/25/2026,41.1,44.1,38.2,38.530000\n"
        s = parse_cboe_csv(cboe)
        self.assertEqual((s.last_date, s.last_close), (date(2026, 11, 25), 38.53))
        fred = b"observation_date,VXNCLS\n2026-11-24,36.42\n2026-11-25,.\n"
        s = parse_fred_csv(fred)
        self.assertEqual((s.last_date, s.last_close), (date(2026, 11, 24), 36.42))

    def test_series_validation(self):
        with self.assertRaises(DataError):
            Series("X", "t", [date(2026, 1, 2), date(2026, 1, 2)], [1.0, 2.0])
        with self.assertRaises(DataError):
            Series("X", "t", [date(2026, 1, 2)], [0.0])


class HttpTest(unittest.TestCase):
    def test_truncated_body_becomes_data_error(self):
        import http.client
        from unittest import mock
        from tqqq_signal.data_sources import http_get

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                raise http.client.IncompleteRead(b"partial", 1000)

        with mock.patch("urllib.request.urlopen", return_value=Resp()) as op:
            with self.assertRaises(DataError):
                http_get("https://example.com/x", retries=2, backoff=0)
        self.assertEqual(op.call_count, 3)                                 # 다시 시도한 뒤 DataError


class MergeTest(unittest.TestCase):
    def test_merge_newer(self):
        base = Series("QQQ", "A", [date(2026, 1, 2), date(2026, 1, 5)], [100.0, 101.0], [99.0, 100.0])
        extra = Series("QQQ", "B", [date(2026, 1, 5), date(2026, 1, 6)], [101.2, 102.0])
        merged, added = merge_newer(base, extra)
        self.assertEqual(added, 1)
        self.assertEqual(merged.closes, [100.0, 101.0, 102.0])
        self.assertAlmostEqual(merged.adjusted[-1], 100.0 * 102.0 / 101.0)
        bad = Series("QQQ", "B", [date(2026, 1, 5), date(2026, 1, 6)], [50.0, 51.0])   # 분할 기준 불일치
        self.assertEqual(merge_newer(base, bad)[1], 0)


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.days = trading_days(date(2024, 1, 2), 300)
        self.prices = synthetic_prices(self.days)

    def test_primary_sources(self):
        getter = FakeGetter(self.days, self.prices)
        m = load_market_data(self.days[0], self.days[-1], self.days[-1], getter)
        self.assertEqual(set(m.etfs), {"QQQ", "QLD", "TQQQ"})
        self.assertTrue(all(s.source == "Yahoo Finance" for s in m.etfs.values()))
        self.assertEqual(m.vxn.source, "Cboe")
        self.assertFalse(any("nasdaq" in u for u in getter.calls))

    def test_fallbacks(self):
        getter = FakeGetter(self.days, self.prices, fail={"yahoo:QLD", "cboe"})
        m = load_market_data(self.days[0], self.days[-1], self.days[-1], getter)
        self.assertEqual(m.etfs["QLD"].source, "Nasdaq")
        self.assertEqual(m.vxn.source, "Yahoo Finance")
        self.assertTrue(any("QLD" in n for n in m.notes))

    def test_stale_cboe_is_topped_up_from_yahoo(self):
        getter = FakeGetter(self.days, self.prices, cboe_days=self.days[:-1])
        m = load_market_data(self.days[0], self.days[-1], self.days[-1], getter)
        self.assertEqual(m.vxn.last_date, self.days[-1])
        self.assertIn("+", m.vxn.source)

    def test_all_sources_fail(self):
        getter = FakeGetter(self.days, self.prices, fail={"yahoo:QQQ", "nasdaq:QQQ"})
        with self.assertRaises(DataError):
            load_market_data(self.days[0], self.days[-1], self.days[-1], getter)


if __name__ == "__main__":
    unittest.main()
