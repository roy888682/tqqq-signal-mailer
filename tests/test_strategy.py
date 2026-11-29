"""결합 규칙 엔진 시험: 문서(docs/strategy.md)의 표와 절차를 항목별로 확인합니다."""
import unittest
from datetime import date, timedelta

from helpers import make_bars
from tqqq_signal.strategy import (CANCELED, OFF, ON, PENDING, RESERVE, SIGNALED, Bar, RuleParams, combine,
                                  disparity_verdict, finalize, pick_from_weights, rsi_verdict, run_engine,
                                  vxn_verdict, weights)

P = RuleParams()


def verdicts(disp, rsi_d, rsi_w, vxn, state=ON):
    b = Bar(date(2024, 1, 8), 100.0, 100.0, disp, rsi_d, rsi_w, None, vxn, None, vxn, False, False)
    return [disparity_verdict(b, state, P), rsi_verdict(b, state, P), vxn_verdict(b, P)]


class CombineRuleTest(unittest.TestCase):
    def check(self, disp, rsi_d, rsi_w, vxn, m, dest, state=ON):
        got_m, got_dest, _ = combine(verdicts(disp, rsi_d, rsi_w, vxn, state))
        self.assertEqual((got_m, got_dest), (m, dest), f"disp={disp} rsi={rsi_d}/{rsi_w} vxn={vxn} {state}")

    def test_document_example(self):
        # 문서의 계산 예시: 이격도 108, 일봉 58·주봉 63, VXN 19 → m=0.5, 감액분 QLD
        self.check(108, 58, 63, 19, 0.5, "QLD")

    def test_phase_table(self):
        self.check(110, 50, 55, 15, 1.0, None)         # 정상 상승
        self.check(110, 50, 55, 18, 0.5, "QLD")        # 변동성 경계(18 이상 21 미만)
        self.check(110, 50, 55, 21, 0.0, "QLD")        # 변동성 보통
        self.check(110, 50, 55, 25, 0.0, "QQQ")        # 변동성 높음
        self.check(115, 50, 55, 15, 0.5, "QQQ")        # 과열(이격도)
        self.check(110, 75, 55, 15, 0.5, "QQQ")        # 과열(일봉 RSI)
        self.check(110, 60, 75, 15, 0.5, "QQQ")        # 과열(주봉 RSI)
        self.check(125, 50, 55, 15, 0.25, "QQQ")       # 극과열(이격도)
        self.check(110, 80, 55, 15, 0.25, "QQQ")       # 극과열(일봉 RSI)
        self.check(100, 50, 55, 15, 0.5, "QLD")        # 휩쏘 구간
        self.check(90, 25, 30, 30, 0.0, RESERVE, OFF)  # OFF: 대기자금(VXN 25 이상 QQQ보다 우선)

    def test_tie_priority(self):
        # 과열 0.5(QQQ)와 VXN 0.5(QLD)가 동률이면 QQQ가 우선
        self.check(116, 50, 55, 19, 0.5, "QQQ")
        m, dest, binding = combine(verdicts(116, 76, 55, 15))
        self.assertEqual((m, dest), (0.5, "QQQ"))
        self.assertEqual(len(binding), 2)

    def test_boundaries(self):
        self.check(103, 50, 55, 15, 1.0, None)         # 103 이상은 정상
        self.check(102.99, 50, 55, 15, 0.5, "QLD")
        self.check(110, 74.99, 74.99, 17.99, 1.0, None)


class PickTest(unittest.TestCase):
    def test_pick_rules(self):
        self.assertEqual(pick_from_weights(weights(1.0, None)), ("TQQQ", False))
        self.assertEqual(pick_from_weights(weights(0.5, "QLD")), ("QLD", False))     # 동률 → 낮은 레버리지
        self.assertEqual(pick_from_weights(weights(0.5, "QQQ")), ("QQQ", False))
        self.assertEqual(pick_from_weights(weights(0.25, "QQQ")), ("QQQ", False))
        self.assertEqual(pick_from_weights(weights(0.0, "QLD")), ("QLD", False))
        self.assertEqual(pick_from_weights(weights(0.0, RESERVE)), ("QQQ", True))   # 매수 보류
        self.assertEqual(pick_from_weights(weights(1.0, None, tqqq_to=RESERVE)), ("QQQ", True))


def events_of(res, kind):
    return [e for e in res.events if e.kind == kind]


class StateMachineTest(unittest.TestCase):
    def test_on_to_off_and_hysteresis(self):
        specs = [{"disp": 110}] * 5 + [{"disp": 98}] * 3 + [{"disp": 96.9}] + [{"disp": 101}] * 3
        res = run_engine(make_bars(specs))
        self.assertEqual(res.state, OFF)
        off = events_of(res, "ON→OFF")
        self.assertEqual(len(off), 1)
        self.assertEqual(off[0].d, res.bars[8].d)       # 97 미만인 첫날
        self.assertEqual(res.today.m, 0.0)

    def test_off_to_on_needs_weekly_rsi(self):
        specs = [{"disp": 95, "rsi_w": 45}] * 3 + [{"disp": 104, "rsi_w": 59}] * 2 + [{"disp": 104, "rsi_w": 61}]
        res = run_engine(make_bars(specs))
        on = events_of(res, "OFF→ON")
        self.assertEqual(len(on), 1)
        self.assertEqual(on[0].d, res.bars[5].d)
        self.assertEqual(res.recovery.steps_done, 1)    # 전환일이 회복 확인 1차

    def test_off_to_on_by_eight_week_streak(self):
        # 2024-01-08(월) OFF 출발, 이후 이격도 104·주봉 RSI 55 → 8번째 주말(2024-03-01) 판정에서 ON
        bars = make_bars([{"disp": 100, "rsi_w": 55}] + [{"disp": 104, "rsi_w": 55}] * 45)
        res = run_engine(bars)
        on = events_of(res, "OFF→ON")
        self.assertEqual(len(on), 1)
        self.assertEqual(on[0].d, date(2024, 3, 1))

    def test_weekly_mode_changes_state_only_on_week_end(self):
        bars = make_bars([{"disp": 110}] * 3 + [{"disp": 95}] + [{"disp": 99}])   # 1/8 월 ~ 1/12 금
        res = run_engine(bars, frequency="weekly")
        self.assertEqual(res.state, ON)                  # 목요일 95였지만 금요일 판정은 99
        self.assertEqual(events_of(res, "ON→OFF"), [])
        bars = make_bars([{"disp": 110}] * 4 + [{"disp": 96}])
        self.assertEqual(run_engine(bars, frequency="weekly").state, OFF)


def capitulation_specs(peak=60.0, base=20.0, base_days=30, state_disp=90.0, rsi=40.0):
    specs = [{"disp": state_disp, "vxn": base, "rsi_d": rsi}] * base_days
    specs += [{"disp": state_disp, "vxn": 41.0, "rsi_d": rsi},
              {"disp": state_disp, "vxn": peak, "rsi_d": rsi},
              {"disp": state_disp, "vxn": peak * 0.92, "vxn_sma": peak, "rsi_d": rsi},
              {"disp": state_disp, "vxn": peak * 0.84, "vxn_sma": peak, "rsi_d": rsi}]
    return specs


class CapitulationTest(unittest.TestCase):
    def trigger_spec(self, peak=60.0, rsi=40.0):
        return {"disp": 90.0, "vxn": peak * 0.78, "vxn_sma": peak * 0.86, "rsi_d": rsi}

    def test_arm_trigger_and_first_tranche(self):
        specs = capitulation_specs() + [self.trigger_spec()]
        res = run_engine(make_bars(specs))
        self.assertIsNotNone(res.trigger)
        self.assertEqual(res.trigger.d, res.bar.d)
        self.assertAlmostEqual(res.trigger.ratio, 3.0)
        self.assertEqual(res.trigger.target, "TQQQ")
        self.assertEqual(res.trigger.tranches[0].status, SIGNALED)
        self.assertEqual(res.pick, "TQQQ")
        self.assertTrue(any(a.kind == "투매 확인 1차" for a in res.actions))

    def test_ratio_buckets(self):
        specs = capitulation_specs(peak=51.0, base=30.0) + [self.trigger_spec(peak=51.0)]
        res = run_engine(make_bars(specs))
        self.assertEqual(res.trigger.target, "QQQ")      # 51/30 = 1.7
        specs = capitulation_specs(peak=42.0, base=30.0) + [self.trigger_spec(peak=42.0)]
        res = run_engine(make_bars(specs))
        self.assertIsNone(res.trigger.target)            # 42/30 = 1.4 → 투입 안 함
        self.assertEqual(res.trigger.tranches, [])
        self.assertTrue(res.pick_hold)

    def test_rsi_below_30_defers_tranche(self):
        specs = capitulation_specs() + [self.trigger_spec(rsi=25.0), {"disp": 90, "vxn": 46, "vxn_sma": 50, "rsi_d": 27},
                                        {"disp": 90, "vxn": 45, "vxn_sma": 49, "rsi_d": 31}]
        res = run_engine(make_bars(specs))
        t1 = res.trigger.tranches[0]
        self.assertEqual(t1.status, SIGNALED)
        self.assertEqual(t1.signal_date, res.bar.d)      # RSI 30 이상으로 마감한 날
        self.assertTrue(t1.deferred_rsi)
        self.assertEqual(len(events_of(res, "1차 연기")), 1)

    def test_new_high_cancels_and_retriggers(self):
        specs = capitulation_specs() + [self.trigger_spec(), {"disp": 90, "vxn": 61.0, "vxn_sma": 50, "rsi_d": 40},
                                        {"disp": 90, "vxn": 48.5, "vxn_sma": 55, "rsi_d": 40}]
        res = run_engine(make_bars(specs))
        self.assertEqual(len(events_of(res, "발동 취소")), 1)
        self.assertEqual(len(events_of(res, "발동")), 2)
        self.assertAlmostEqual(res.trigger.ratio, 61.0 / 20.0)   # 분모는 처음 경계 진입 기준 그대로
        self.assertEqual(res.trigger.d, res.bar.d)

    def test_trigger_waits_while_on(self):
        specs = capitulation_specs(state_disp=110.0) + [
            {"disp": 110, "vxn": 46.8, "vxn_sma": 52, "rsi_d": 40},      # 조건 충족이지만 ON
            {"disp": 95, "vxn": 46.0, "vxn_sma": 51, "rsi_d": 40}]       # OFF 전환일에 발동
        res = run_engine(make_bars(specs))
        self.assertEqual(res.state, OFF)
        self.assertEqual(len(events_of(res, "발동")), 1)
        self.assertEqual(res.trigger.d, res.bar.d)

    def test_disarm_below_25(self):
        specs = capitulation_specs() + [{"disp": 90, "vxn": 24.9, "vxn_sma": 40, "rsi_d": 40}]
        res = run_engine(make_bars(specs))
        self.assertIsNone(res.arm)
        self.assertEqual(len(events_of(res, "경계 해제")), 1)

    def test_second_tranche_after_four_weeks(self):
        specs = capitulation_specs() + [self.trigger_spec()] + [{"disp": 90, "vxn": 35, "vxn_sma": 36, "rsi_d": 40}] * 25
        bars = make_bars(specs)
        res = run_engine(bars)
        t1, t2 = res.trigger.tranches[0], res.trigger.tranches[1]
        self.assertEqual(t2.status, SIGNALED)
        expected = next(b.d for b in bars if b.d >= t1.signal_date + timedelta(days=28))
        self.assertEqual(t2.signal_date, expected)
        self.assertFalse(t2.advanced)

    def test_divergence_advances_second_tranche(self):
        base = {"disp": 90, "vxn": 20.0, "rsi_d": 40.0, "close": 100.0}
        specs = [base] * 45
        specs += [dict(base, vxn=41.0), dict(base, vxn=60.0), dict(base, vxn=55.2, vxn_sma=60),
                  dict(base, vxn=50.4, vxn_sma=60), dict(base, vxn=46.8, vxn_sma=51.6),
                  dict(base, vxn=40.0, vxn_sma=50), dict(base, vxn=39.0, vxn_sma=48, close=95.0, rsi_d=45.0)]
        res = run_engine(make_bars(specs))
        t2 = res.trigger.tranches[1]
        self.assertIsNotNone(res.divergence_today)
        self.assertEqual(t2.status, SIGNALED)
        self.assertTrue(t2.advanced)
        self.assertEqual(t2.signal_date, res.bar.d)

    def test_recovery_cancels_tranches_and_spaces_steps(self):
        # 발동 2024-02-27(화) → 2/28 OFF→ON(회복 1차) → 7일 뒤 3/6 회복 2차 → 데이터는 3/8까지
        specs = capitulation_specs() + [self.trigger_spec()] + [{"disp": 104, "rsi_w": 62, "vxn": 30, "vxn_sma": 31}] * 8
        bars = make_bars(specs)
        res = run_engine(bars)
        self.assertEqual(res.state, ON)
        self.assertEqual([t.status for t in res.trigger.tranches], [SIGNALED, CANCELED, CANCELED])
        self.assertEqual(res.recovery.steps_done, 2)
        d1, d2 = res.recovery.step_dates
        self.assertGreaterEqual((d2 - d1).days, 7)
        weekly = run_engine(bars, frequency="weekly")
        self.assertTrue(all(t.status != PENDING for t in weekly.trigger.tranches))

    def test_new_high_rearms_after_recovery_cancel(self):
        # 발동 → OFF→ON(남은 회차 취소) → 다시 OFF → 경계 진입 후 새 최고치 → 다시 발동할 수 있어야 함
        specs = capitulation_specs() + [self.trigger_spec(),
                                        {"disp": 104, "rsi_w": 62, "vxn": 45, "vxn_sma": 50},
                                        {"disp": 96, "vxn": 44, "vxn_sma": 48},
                                        {"disp": 95, "vxn": 65, "vxn_sma": 50},
                                        {"disp": 95, "vxn": 50, "vxn_sma": 58}]
        res = run_engine(make_bars(specs))
        self.assertEqual(len(events_of(res, "발동")), 2)
        self.assertEqual(res.trigger.d, res.bar.d)

    def test_recovery_stops_when_off_again(self):
        specs = [{"disp": 95, "rsi_w": 45}] * 3 + [{"disp": 104, "rsi_w": 61}] + [{"disp": 99}] * 2 + [{"disp": 96}] * 8
        res = run_engine(make_bars(specs))
        self.assertEqual(res.state, OFF)
        self.assertEqual(res.recovery.steps_done, 1)
        self.assertIsNotNone(res.recovery.stopped)


class ExecutionTimingTest(unittest.TestCase):
    def test_daily_rsi_below_30_sends_tqqq_share_to_reserve(self):
        res = run_engine(make_bars([{"disp": 110, "rsi_d": 50}] * 3 + [{"disp": 110, "rsi_d": 25}]))
        self.assertEqual(res.period.tqqq_status, "대기자금 이전")
        self.assertEqual((res.pick, res.pick_hold), ("QQQ", True))
        regular = res.actions[0]
        self.assertEqual(regular.split[RESERVE], 1.0)

    def test_weekly_pullback_day(self):
        # 1/12(금) 판정(m=1) → 다음 주 화요일 RSI 40 → 눌림일 신호
        specs = [{"disp": 110, "rsi_d": 55}] * 5 + [{"disp": 110, "rsi_d": 55}, {"disp": 110, "rsi_d": 40}]
        res = run_engine(make_bars(specs), frequency="weekly")
        self.assertEqual(res.period.judge_date, date(2024, 1, 12))
        self.assertEqual(res.period.tqqq_status, "눌림일 신호")
        self.assertEqual(res.period.tqqq_signal_date, res.bar.d)
        self.assertTrue(any(a.kind == "TQQQ 몫 집행" for a in res.actions))

    def test_weekly_period_end_fallback(self):
        week = [{"disp": 110, "rsi_d": 55}] * 5
        res = run_engine(make_bars(week + [{"disp": 110, "rsi_d": 55}] * 3 + [{"disp": 110, "rsi_d": 50}]),
                         frequency="weekly")
        closed = [a for a in res.actions if a.kind == "직전 주기 TQQQ 몫"]
        self.assertEqual(closed[0].split, {"TQQQ": 1.0})       # 눌림일 없이 주기 말 RSI 50 → 매수
        res = run_engine(make_bars(week + [{"disp": 110, "rsi_d": 55}] * 3 + [{"disp": 110, "rsi_d": 25}]),
                         frequency="weekly")
        closed = [a for a in res.actions if a.kind == "직전 주기 TQQQ 몫"]
        self.assertEqual(closed[0].split, {RESERVE: 1.0})      # 주기 말 RSI 25 → 대기자금


class WeightCapTest(unittest.TestCase):
    def test_cap_on_regular_and_tie_recomputed(self):
        res = run_engine(make_bars([{"disp": 110}] + [{"disp": 100, "vxn": 15}] * 3))   # ON 후 휩쏘 구간: TQQQ 0.5 + QLD 0.5
        self.assertEqual(res.pick, "QLD")
        fin = finalize(res, cap_over=True)                                 # → QLD 0.5 + QQQ 0.5, 동률이면 QQQ
        self.assertEqual(fin.weights.get("TQQQ", 0), 0)
        self.assertEqual((fin.pick, fin.hold, fin.cap_applied), ("QQQ", False, True))

    def test_cap_on_tranche_day_keeps_reserve(self):
        specs = capitulation_specs() + [CapitulationTest().trigger_spec()]
        res = run_engine(make_bars(specs))
        fin = finalize(res, cap_over=True)
        tranche = next(a for a in fin.actions if a.kind.startswith("투매 확인"))
        self.assertEqual(tranche.split, {RESERVE: 1.0})                    # 상한 초과 → 분할분은 대기자금에 남김
        self.assertEqual((fin.pick, fin.hold), ("QQQ", True))              # 아무것도 사지 않음

    def test_cap_on_recovery_step(self):
        specs = [{"disp": 95, "rsi_w": 45}] * 3 + [{"disp": 104, "rsi_w": 61, "vxn": 19}]
        res = run_engine(make_bars(specs))
        fin = finalize(res, cap_over=True)
        step = next(a for a in fin.actions if a.kind.startswith("회복 확인"))
        self.assertEqual(step.split.get("TQQQ", 0), 0)
        self.assertGreater(step.split.get("QQQ", 0), 0)


if __name__ == "__main__":
    unittest.main()
