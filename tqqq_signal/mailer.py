"""Gmail SMTP 메일 발송(텍스트 + HTML).

Gmail은 계정 비밀번호 대신 '앱 비밀번호'(2단계 인증 필요)로 로그인합니다.
기본은 smtp.gmail.com:465(SSL)이고, 연결이 끊기면 587(STARTTLS)로 바꿔 다시 시도합니다.
"""
from __future__ import annotations

import smtplib
import ssl
import time
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Callable

# 다시 시도할 만한 일시적 오류(연결 끊김·시간 초과·TLS 오류 등). 비밀번호·수신자 오류는 다시 해도 같으므로 제외합니다.
RETRYABLE = (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, smtplib.SMTPHeloError,
             smtplib.SMTPNotSupportedError, ssl.SSLError, TimeoutError, ConnectionError)
FINAL = (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused,
         smtplib.SMTPDataError)


class MailSendError(smtplib.SMTPException):
    """여러 번 시도했지만 보내지 못했을 때. 어느 포트·어느 단계에서 실패했는지 담습니다."""


def build_message(settings, subject: str, text_body: str, html_body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = Address(display_name=settings.sender_name, addr_spec=settings.mail_from)
    msg["To"] = ", ".join(settings.mail_to)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=settings.mail_from.split("@")[-1] or "localhost")
    msg.set_content(text_body)                       # 텍스트 파트(HTML을 못 여는 메일 앱용)
    msg.add_alternative(html_body, subtype="html")   # HTML 파트
    return msg


def _ports(settings) -> list:
    """시도할 포트 순서: 설정한 포트 먼저, Gmail 이면 다른 표준 포트(465↔587)를 예비로."""
    ports = [settings.smtp_port]
    if settings.smtp_host == "smtp.gmail.com":
        ports.append(587 if settings.smtp_port == 465 else 465)
    return ports


def _open(settings, port: int) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if port == 465:
        return smtplib.SMTP_SSL(settings.smtp_host, port, timeout=60, context=context)
    server = smtplib.SMTP(settings.smtp_host, port, timeout=60)
    server.ehlo()
    server.starttls(context=context)
    server.ehlo()
    return server


def _login(server: smtplib.SMTP, user: str, password: str) -> None:
    """AUTH PLAIN 한 가지로만 로그인합니다.

    smtplib.login() 은 PLAIN 이 실패하면 LOGIN 방식으로 다시 시도하는데, Gmail 은 첫 실패 뒤 연결을 끊어 버립니다.
    그러면 진짜 원인(535 '주소·비밀번호 불일치')이 'Connection unexpectedly closed' 로 가려지므로,
    PLAIN 만 써서 Gmail 의 실제 거절 사유가 SMTPAuthenticationError 로 드러나게 합니다.
    """
    server.ehlo_or_helo_if_needed()
    if "PLAIN" in str(server.esmtp_features.get("auth", "")).upper().split():
        server.user, server.password = user, password
        server.auth("PLAIN", server.auth_plain)
    else:
        server.login(user, password)


def send_email(settings, subject: str, text_body: str, html_body: str, attempts: int = 3,
               wait_seconds: float = 20.0, sleep: Callable = time.sleep, log: Callable = None) -> None:
    """메일을 보냅니다. 연결이 끊기는 일시적 오류는 포트를 바꿔 가며 attempts 번까지 다시 시도합니다."""
    msg = build_message(settings, subject, text_body, html_body)
    failures = []
    for attempt in range(1, attempts + 1):
        for port in _ports(settings):
            stage = "연결"
            try:
                server = _open(settings, port)
                with server:
                    stage = "로그인"
                    _login(server, settings.smtp_username or settings.mail_from, settings.smtp_password)
                    stage = "발송"
                    server.send_message(msg)
                return
            except FINAL:
                raise
            except RETRYABLE + (OSError,) as exc:
                failures.append(f"{attempt}회차 {port}번 포트 {stage} 단계: {type(exc).__name__}: {exc}")
                if log:
                    log(f"메일 발송 재시도 필요 — {failures[-1]}")
        if attempt < attempts:
            sleep(wait_seconds * attempt)
    hint = ""
    if any("로그인 단계" in f for f in failures):
        hint = (" 로그인 단계에서 끊겼습니다. 보내는 Gmail 주소(MAIL_FROM)와 그 계정의 앱 비밀번호(GMAIL_APP_PASSWORD)를 "
                "다시 확인하세요(앱 비밀번호 16자리, 계정 비밀번호 아님).")
    raise MailSendError("메일을 보내지 못했습니다: " + " / ".join(failures) + hint)
