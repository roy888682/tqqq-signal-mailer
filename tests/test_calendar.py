import unittest
from datetime import date, datetime, timedelta

from tqqq_signal import market_calendar as cal


class HolidayTest(unittest.TestCase):
    def test_2026_holidays(self):
        expected = {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
                    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25)}
        self.assertEqual(set(cal.nyse_holidays(2026)), expected)

    def test_2027_observed_rules(self):
        h = cal.nyse_holidays(2027)
        for d in (date(2027, 1, 1), date(2027, 3, 26), date(2027, 6, 18), date(2027, 7, 5), date(2027, 12, 24)):
            self.assertIn(d, h)

    def test_new_year_on_saturday_not_observed(self):
        self.assertTrue(cal.is_trading_day(date(2021, 12, 31)))      # 2022-01-01 토요일
        self.assertNotIn(date(2021, 12, 31), cal.nyse_holidays(2021))

    def test_easter(self):
        self.assertEqual(cal.easter_sunday(2024), date(2024, 3, 31))
        self.assertEqual(cal.easter_sunday(2025), date(2025, 4, 20))
        self.assertEqual(cal.easter_sunday(2026), date(2026, 4, 5))

    def test_week_and_month_ends(self):
        self.assertEqual(cal.last_trading_day_of_week(date(2026, 3, 30)), date(2026, 4, 2))   # 성금요일 주
        self.assertEqual(cal.last_trading_day_of_week(date(2026, 11, 23)), date(2026, 11, 27))
        self.assertEqual(cal.last_trading_day_of_month(date(2026, 7, 1)), date(2026, 7, 31))
        self.assertEqual(cal.next_trading_day(date(2026, 11, 25)), date(2026, 11, 27))
        self.assertEqual(cal.previous_trading_day(date(2026, 11, 27)), date(2026, 11, 25))

    def test_special_closure(self):
        self.assertFalse(cal.is_trading_day(date(2025, 1, 9)))


class TimezoneTest(unittest.TestCase):
    def test_dst_switches(self):
        utc = cal.UTC
        self.assertEqual(cal.eastern_offset(datetime(2026, 3, 8, 6, 59, tzinfo=utc)), timedelta(hours=-5))
        self.assertEqual(cal.eastern_offset(datetime(2026, 3, 8, 7, 0, tzinfo=utc)), timedelta(hours=-4))
        self.assertEqual(cal.eastern_offset(datetime(2026, 11, 1, 5, 59, tzinfo=utc)), timedelta(hours=-4))
        self.assertEqual(cal.eastern_offset(datetime(2026, 11, 1, 6, 0, tzinfo=utc)), timedelta(hours=-5))

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            cal.to_eastern(datetime(2026, 1, 1, 0, 0))


def kst(y, m, d, h=8, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=cal.KST)


class SessionTest(unittest.TestCase):
    def test_scheduled_runs(self):
        s = cal.session_info(kst(2026, 11, 24))          # 화 08:00 KST = 월 18:00 EST
        self.assertEqual((s.target, s.holiday, s.expected), (date(2026, 11, 23), None, date(2026, 11, 23)))
        s = cal.session_info(kst(2026, 11, 28))          # 토 08:00 KST = 금 18:00 EST
        self.assertEqual(s.expected, date(2026, 11, 27))
        self.assertEqual(s.next_session, date(2026, 11, 30))
        s = cal.session_info(kst(2026, 7, 1))            # 서머타임: 수 08:00 KST = 화 19:00 EDT
        self.assertEqual(s.expected, date(2026, 6, 30))

    def test_holiday(self):
        s = cal.session_info(kst(2026, 11, 27))          # 금 08:00 KST = 목(추수감사절) 18:00
        self.assertEqual(s.target, date(2026, 11, 26))
        self.assertEqual(s.holiday, "추수감사절")
        self.assertEqual(s.expected, date(2026, 11, 25))
        self.assertEqual(s.next_session, date(2026, 11, 27))

    def test_before_close_uses_previous_day(self):
        s = cal.session_info(kst(2026, 11, 25, 5, 10))   # 수 05:10 KST = 화 15:10 EST(장중)
        self.assertEqual(s.expected, date(2026, 11, 23))
        s = cal.session_info(kst(2026, 11, 25, 6, 20))   # 화 16:20 EST: 마감 후
        self.assertEqual(s.expected, date(2026, 11, 24))

    def test_early_close_sessions(self):
        self.assertTrue(cal.early_close(date(2026, 11, 27)))             # 추수감사절 다음 날
        self.assertTrue(cal.early_close(date(2026, 12, 24)))             # 목요일 크리스마스이브
        self.assertTrue(cal.early_close(date(2025, 7, 3)))
        self.assertFalse(cal.early_close(date(2026, 7, 2)))              # 2026년은 7/3(금)이 대체 휴장
        s = cal.session_info(kst(2026, 11, 28, 4, 0))    # 금 14:00 EST: 13:00 조기 폐장 뒤
        self.assertEqual((s.expected, s.holiday), (date(2026, 11, 27), None))

    def test_weekend_run(self):
        s = cal.session_info(kst(2026, 11, 30))          # 월 08:00 KST = 일 18:00 → 금요일
        self.assertEqual((s.target, s.holiday), (date(2026, 11, 27), None))


if __name__ == "__main__":
    unittest.main()
