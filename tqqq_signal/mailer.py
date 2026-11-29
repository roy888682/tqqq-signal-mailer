"""Gmail SMTP 메일 발송(텍스트 + HTML).

Gmail은 계정 비밀번호 대신 '앱 비밀번호'(2단계 인증 필요)로 로그인합니다.
기본값: smtp.gmail.com:465 (SSL). 587을 쓰면 STARTTLS로 연결합니다.
"""
from __future__ import annotations

import smtplib
import ssl
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid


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


def send_email(settings, subject: str, text_body: str, html_body: str) -> None:
    msg = build_message(settings, subject, text_body, html_body)
    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=60, context=context)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=60)
        server.starttls(context=context)
    with server:
        server.login(settings.smtp_username or settings.mail_from, settings.smtp_password)
        server.send_message(msg)
