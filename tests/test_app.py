"""전체 흐름 시험: 가짜 네트워크·가짜 SMTP로 수집 → 판정 → 리포트 → 발송까지."""
import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from email import message_from_bytes
from email.policy import default as default_policy
from pathlib import Path
from unittest import mock

from helpers import FakeGetter, hard_words, synthetic_prices, trading_days
from tqqq_signal import market_calendar as cal
from tqqq_signal.app import main, run
from tqqq_signal.config import ConfigError, Settings, load_dotenv, parse_holdings
from tqqq_signal.data_sources import DataError
from tqqq_signal.mailer import build_message

ETFS = ("QQQ", "QLD", "TQQQ")


def make_settings(tmp: str, **kw) -> Settings:
    base = dict(mail_from="sender@example.com", mail_to=["inbox@example.com"], smtp_password="abcdefghijklmnop",
                output_dir=Path(tmp), history_years=3, stale_retries=0)
    base.update(kw)
    s = Settings(**base)
    s.validate()
    return s


class RunTest(unittest.TestCase):
    def setUp(self):
        # GitHub Actions 안에서 테스트해도 가짜 결과가 실행 요약·경고 표시에 섞이지 않게 합니다.
        patcher = mock.patch.dict(os.environ, {})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("GITHUB_ACTIONS", None)
        os.environ.pop("GITHUB_STEP_SUMMARY", None)
        self.tmp = tempfile.mkdtemp()
        self.days = trading_days(date(2023, 6, 1), 620)
        self.prices = synthetic_prices(self.days)
        last = self.days[-1]
        # 마지막 거래일 다음 날 08:00 KST = 그 거래일 장 마감 뒤(미국 동부 18:00/19:00)
        self.now = datetime(last.year, last.month, last.day, 8, 0, tzinfo=cal.KST) + timedelta(days=1)
        self.sent = []

    def sender(self, settings, subject, text, html):
        self.sent.append((subject, text, html))

    def test_full_run_sends_email(self):
        settings = make_settings(self.tmp)
        result = run(settings, now=self.now, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        self.assertTrue(result.sent)
        subject, text, html = self.sent[0]
        self.assertTrue(subject.startswith("[TQQQ 신호]"))
        self.assertRegex(subject, r"^\[TQQQ 신호\] \d+/\d+\([월화수목금]\) ((TQQQ|QLD|QQQ) 추천|아무것도 추천하지 않음)( \d+%)?$")
        for sym in ETFS:                                          # 세 ETF 종가가 모두 본문에 있어야 함
            close = self.prices[sym][-1]
            self.assertIn(f"${close:,.2f}", text)
            self.assertIn(f"${close:,.2f}", html)
        self.assertIn(result.report.summary.pick, ETFS)
        for title in ("오늘의 답", "왜 그럴까요?", "오늘 할 일", "QQQ, QLD, TQQQ가 뭐예요?", "투자 권유나 투자자문"):
            self.assertIn(title, text)
            self.assertIn(title, html)
        self.assertEqual(hard_words(text.split("-----")[0]) + hard_words(html), [])
        data = json.loads(Path(result.files[2]).read_text(encoding="utf-8"))
        self.assertEqual(data["date"], self.days[-1].isoformat())
        self.assertIn(data["pick"], ETFS)
        self.assertIn(data["recommendation"]["title"], subject)
        self.assertIn("<html", html)
        self.assertNotIn("sender@example.com", text)              # 주소는 본문에 넣지 않음

    def test_app_data_block_round_trip(self):
        import re
        from tqqq_signal.report import decode_app_block
        settings = make_settings(self.tmp, dry_run=True)
        result = run(settings, now=self.now, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        text = result.report.text
        # Gmail 이 텍스트를 돌려줄 때처럼 연속 공백을 하나로 줄여도 그대로 읽혀야 함
        squeezed = re.sub(r"[ \t]+", " ", text).replace("\n", "\r\n")
        data = decode_app_block(squeezed)
        self.assertEqual(data["v"], 1)
        self.assertEqual(data["date"], self.days[-1].isoformat())
        self.assertEqual(data["pick"], result.report.summary.pick)
        self.assertEqual(set(data["prices"]), set(ETFS))
        self.assertTrue(data["sections"] and data["snapshots"])
        self.assertNotIn("example.com", json.dumps(data, ensure_ascii=False))     # 주소는 데이터에 없음
        self.assertNotIn("TQQQ-SIGNAL-DATA", result.report.html)                 # 보이는 HTML 파트에는 넣지 않음

    def test_dry_run_does_not_send(self):
        settings = make_settings(self.tmp, dry_run=True)
        result = run(settings, now=self.now, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        self.assertFalse(result.sent)
        self.assertEqual(self.sent, [])
        self.assertTrue(Path(result.files[0]).is_file())

    def test_weekly_and_amounts(self):
        settings = make_settings(self.tmp, frequency="weekly", dca_amount=300000.0, reserve_balance=1200000.0)
        result = run(settings, now=self.now, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        self.assertIn("에 정했어요", result.report.text)
        self.assertIn("적용 중인 판정일", json.dumps(result.report.app, ensure_ascii=False))

    def test_weight_cap_moves_tqqq_to_qqq(self):
        settings = make_settings(self.tmp, holdings={"QQQ": 1, "QLD": 1, "TQQQ": 1000}, tqqq_weight_cap=0.2)
        result = run(settings, now=self.now, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        data = result.report.data
        self.assertNotEqual(result.report.summary.pick, "TQQQ")
        self.assertIn("TQQQ 평가 비중", json.dumps(result.report.app, ensure_ascii=False))
        self.assertEqual(data["weights"].get("TQQQ", 0), 0)
        self.assertTrue(all(a["split"].get("TQQQ", 0) == 0 for a in data["actions"]))
        if data["cap_applied"]:
            self.assertIn("QQQ로", result.report.summary.headline)
            self.assertIn("TQQQ를 이미 많이 갖고 있어서", result.report.text)

    def test_weekly_and_monthly_every_recent_day(self):
        # 주·월 적립에서 TQQQ 몫이 눌림일을 기다리는 날에도 리포트가 만들어져야 합니다(과거 회귀 버그).
        getter = FakeGetter(self.days, self.prices)
        for freq in ("weekly", "monthly"):
            for d in self.days[-35:]:
                settings = make_settings(self.tmp, frequency=freq, as_of=d, dry_run=True, dca_amount=100.0)
                result = run(settings, now=self.now, getter=getter, sender=self.sender)
                self.assertEqual(result.report.data["date"], d.isoformat())
                self.assertIn("오늘 할 일", result.report.text)
                self.assertEqual(hard_words(result.report.html), [])

    def test_as_of_after_last_close_is_clamped(self):
        settings = make_settings(self.tmp, as_of=self.days[-1] + timedelta(days=3), dry_run=True)
        early = self.now - timedelta(days=1)                       # 마지막 거래일 장이 끝나기 전
        result = run(settings, now=early, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        self.assertLess(result.report.data["date"], self.days[-1].isoformat())

    def test_stale_run_never_points_to_a_past_open(self):
        settings = make_settings(self.tmp, stale_retries=0)
        nxt = cal.next_trading_day(self.days[-1])
        late_now = datetime(nxt.year, nxt.month, nxt.day, 8, 0, tzinfo=cal.KST) + timedelta(days=1)
        result = run(settings, now=late_now, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        self.assertGreater(result.report.data["next_session"], nxt.isoformat())

    def test_holiday_skip_and_notify(self):
        thanksgiving_next_morning = datetime(2025, 11, 28, 8, 0, tzinfo=cal.KST)
        settings = make_settings(self.tmp, holiday_email="skip")

        def no_network(*a, **k):
            raise AssertionError("휴장 건너뛰기에서는 시세를 받지 않아야 합니다")
        result = run(settings, now=thanksgiving_next_morning, getter=no_network, sender=self.sender)
        self.assertFalse(result.sent)
        self.assertIn("추수감사절", result.skipped_reason)

        days = trading_days(date(2023, 6, 1), 640)
        days = [d for d in days if d <= date(2025, 11, 26)]
        prices = synthetic_prices(days)
        settings = make_settings(self.tmp, holiday_email="notify")
        result = run(settings, now=thanksgiving_next_morning, getter=FakeGetter(days, prices), sender=self.sender)
        self.assertTrue(result.sent)
        self.assertIn("휴장", self.sent[-1][0])
        self.assertIn("추수감사절", result.report.text)

    def test_stale_data_waits_then_warns(self):
        settings = make_settings(self.tmp, stale_retries=2, stale_wait_seconds=1)
        waits = []
        nxt = cal.next_trading_day(self.days[-1])                 # 데이터에 없는 다음 거래일의 종가를 기대
        late_now = datetime(nxt.year, nxt.month, nxt.day, 8, 0, tzinfo=cal.KST) + timedelta(days=1)
        result = run(settings, now=late_now, getter=FakeGetter(self.days, self.prices), sender=self.sender,
                     sleep=waits.append)
        self.assertEqual(waits, [1, 1])
        self.assertTrue(any("데이터 지연" in w for w in result.report.warnings))
        self.assertIn("지난 값으로 계산한 부분", result.report.html)

    def test_as_of_history(self):
        settings = make_settings(self.tmp, as_of=date(2025, 6, 13), dry_run=True)
        result = run(settings, now=self.now, getter=FakeGetter(self.days, self.prices), sender=self.sender)
        self.assertEqual(result.report.data["date"], "2025-06-13")


class MailTest(unittest.TestCase):
    def test_message_structure(self):
        s = Settings(mail_from="sender@example.com", mail_to=["a@example.com", "b@example.com"])
        msg = build_message(s, "[TQQQ 신호] 한글 제목", "본문", "<p>본문</p>")
        parsed = message_from_bytes(msg.as_bytes(), policy=default_policy)
        self.assertEqual(parsed["Subject"], "[TQQQ 신호] 한글 제목")
        self.assertEqual(parsed["To"], "a@example.com, b@example.com")
        self.assertEqual([p.get_content_type() for p in parsed.iter_parts()], ["text/plain", "text/html"])


class FakeSMTP:
    """smtplib.SMTP/SMTP_SSL 대역. script 에 포트별 동작을 넣습니다: 'ok' | 'drop-login' | 'drop-connect' | 'auth'."""
    script: dict = {}
    sent: list = []
    esmtp_features: dict = {}        # AUTH 목록이 없으면 mailer 가 smtplib.login 경로를 씀

    def __init__(self, host, port, timeout=None, context=None):
        self.port = port
        if self.script.get(port) == "drop-connect":
            import smtplib
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        return (250, b"ok")

    def ehlo_or_helo_if_needed(self):
        return None

    def starttls(self, context=None):
        return (220, b"ok")

    def login(self, user, password):
        import smtplib
        action = self.script.get(self.port)
        if action == "drop-login":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        if action == "auth":
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    def send_message(self, msg):
        FakeSMTP.sent.append((self.port, msg["Subject"]))


class SendRetryTest(unittest.TestCase):
    def setUp(self):
        FakeSMTP.sent = []
        self.settings = Settings(mail_from="sender@example.com", mail_to=["a@example.com"], smtp_password="x")
        p1 = mock.patch("smtplib.SMTP_SSL", FakeSMTP)
        p2 = mock.patch("smtplib.SMTP", FakeSMTP)
        p1.start(), p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    def send(self, script, **kw):
        from tqqq_signal.mailer import send_email
        FakeSMTP.script = script
        waits = []
        send_email(self.settings, "제목", "본문", "<p>본문</p>", sleep=waits.append, **kw)
        return waits

    def test_falls_back_to_587_when_465_drops(self):
        self.send({465: "drop-login", 587: "ok"})
        self.assertEqual(FakeSMTP.sent, [(587, "제목")])

    def test_retries_then_reports_stage(self):
        from tqqq_signal.mailer import MailSendError
        with self.assertRaises(MailSendError) as ctx:
            self.send({465: "drop-login", 587: "drop-connect"}, attempts=2, wait_seconds=1)
        text = str(ctx.exception)
        self.assertIn("465번 포트 로그인 단계", text)
        self.assertIn("587번 포트 연결 단계", text)
        self.assertIn("GMAIL_APP_PASSWORD", text)

    def test_plain_auth_surfaces_real_gmail_reason(self):
        # Gmail 은 PLAIN 실패 뒤 연결을 끊으므로 PLAIN 하나만 써서 535 사유가 그대로 드러나야 함
        import smtplib
        from tqqq_signal.mailer import _login

        class GmailLike:
            esmtp_features = {"auth": " LOGIN PLAIN XOAUTH2"}
            calls = []

            def ehlo_or_helo_if_needed(self):
                pass

            def auth_plain(self, challenge=None):
                return "x"

            def auth(self, mechanism, obj, initial_response_ok=True):
                self.calls.append(mechanism)
                raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")

            def login(self, user, password):
                raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

        server = GmailLike()
        with self.assertRaises(smtplib.SMTPAuthenticationError) as ctx:
            _login(server, "sender@example.com", "wrong")
        self.assertEqual(ctx.exception.smtp_code, 535)
        self.assertEqual(server.calls, ["PLAIN"])

    def test_auth_error_is_not_retried(self):
        import smtplib
        with self.assertRaises(smtplib.SMTPAuthenticationError):
            self.send({465: "auth", 587: "ok"})
        self.assertEqual(FakeSMTP.sent, [])


class ConfigTest(unittest.TestCase):
    def test_parse_holdings(self):
        self.assertEqual(parse_holdings("QQQ=10, qld:2.5;TQQQ=30"), {"QQQ": 10.0, "QLD": 2.5, "TQQQ": 30.0})
        self.assertEqual(parse_holdings("QQQ = 10, TQQQ: 35"), {"QQQ": 10.0, "TQQQ": 35.0})
        self.assertEqual(parse_holdings(""), {})
        with self.assertRaises(ConfigError):
            parse_holdings("SPY=1")

    def test_mask_addresses(self):
        from tqqq_signal.config import mask_addresses, mask_email
        text = mask_addresses("refused: {'second.person@example.org': 550} from first@example.com")
        self.assertNotIn("second.person@", text)
        self.assertNotIn("first@", text)
        self.assertIn("se***@example.org", text)
        self.assertEqual(mask_email("first@example.com; second@example.org"), "fi***@example.com; se***@example.org")

    def test_from_env(self):
        env = {"MAIL_FROM": "sender@example.com", "MAIL_TO": "a@example.com, b@example.com",
               "SMTP_PASSWORD": "abcd efgh ijkl mnop", "DCA_FREQUENCY": "Weekly", "TQQQ_WEIGHT_CAP": "20",
               "DCA_AMOUNT": "300,000", "AS_OF": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            s = Settings.from_env()
        self.assertEqual(s.mail_to, ["a@example.com", "b@example.com"])
        self.assertEqual(s.smtp_password, "abcdefghijklmnop")
        self.assertEqual(s.frequency, "weekly")
        self.assertAlmostEqual(s.tqqq_weight_cap, 0.2)
        self.assertEqual(s.dca_amount, 300000.0)
        s.check_mail()

    def test_invalid_values(self):
        with mock.patch.dict(os.environ, {"DCA_FREQUENCY": "hourly"}):
            with self.assertRaises(ConfigError):
                Settings.from_env()
        s = Settings(mail_from="not-an-email", mail_to=["a@example.com"], smtp_password="x")
        with self.assertRaises(ConfigError):
            s.check_mail()
        with self.assertRaises(ConfigError):
            Settings(mail_to=[], smtp_password="").check_mail()

    def test_load_dotenv(self):
        tmp = Path(tempfile.mkdtemp()) / ".env"
        tmp.write_text("# 주석\nTQS_A=1\nexport TQS_B=\"two words\"\nTQS_C=3 # trailing\nTQS_D=\"a@example.com\" # me\n",
                       encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("TQS_A", "TQS_B", "TQS_C", "TQS_D"):
                os.environ.pop(k, None)
            load_dotenv(tmp)
            self.assertEqual((os.environ["TQS_A"], os.environ["TQS_B"], os.environ["TQS_C"], os.environ["TQS_D"]),
                             ("1", "two words", "3", "a@example.com"))


class MainTest(unittest.TestCase):
    def test_main_returns_1_on_data_error(self):
        with mock.patch("tqqq_signal.app.run", side_effect=DataError("network down")), \
                mock.patch.dict(os.environ, {"DRY_RUN": "true"}):
            self.assertEqual(main(["--dry-run", "--no-wait"]), 1)

    def test_main_handles_unexpected_errors_and_notifies(self):
        env = {"MAIL_FROM": "sender@example.com", "MAIL_TO": "inbox@example.com", "SMTP_PASSWORD": "x", "DRY_RUN": ""}
        with mock.patch("tqqq_signal.app.run", side_effect=AttributeError("boom")), \
                mock.patch("tqqq_signal.app.send_email") as sent, \
                mock.patch("tqqq_signal.app.load_dotenv"), mock.patch.dict(os.environ, env):
            self.assertEqual(main(["--no-wait"]), 1)
        self.assertEqual(sent.call_count, 1)                  # 실패 안내 메일
        self.assertIn("실행 실패", sent.call_args[0][1])

    def test_credential_shape_hides_values(self):
        from tqqq_signal.app import _credential_shape
        ok = _credential_shape(Settings(mail_from="sender@gmail.com", smtp_password="abcdefghijklmnop"))
        self.assertIn("se***@gmail.com", ok)
        self.assertIn("형식과 일치", ok)
        self.assertNotIn("abcdefghijklmnop", ok)
        bad = _credential_shape(Settings(mail_from="me@company.com", smtp_password="MyPass123!"))
        self.assertIn("gmail.com 주소가 아님", bad)
        self.assertIn("10자", bad)
        self.assertNotIn("MyPass123!", bad)

    def test_main_requires_mail_settings(self):
        env = {"MAIL_FROM": "", "MAIL_TO": "", "SMTP_PASSWORD": "", "DRY_RUN": ""}
        with mock.patch.dict(os.environ, env), mock.patch("tqqq_signal.app.load_dotenv"):
            self.assertEqual(main([]), 1)


if __name__ == "__main__":
    unittest.main()
