"""실행 흐름: 시세 수집 → 지금 사면 오를 가능성 세기 → 리포트 생성 → 메일 발송.

    python -m tqqq_signal              # 메일 발송(설정 필요)
    python -m tqqq_signal --dry-run    # 메일 없이 reports/ 에 결과만 저장
    python -m tqqq_signal --dry-run --as-of 2025-04-14   # 과거 특정 날짜 기준으로 시험
"""
from __future__ import annotations

import argparse
import json
import os
import smtplib
import sys
import time
import traceback
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from . import market_calendar as cal
from .analysis import build_relationship, compute_holdings
from .chances import HISTORY_START, outlook, read_history
from .config import ROOT, ConfigError, Settings, env_bool, env_str, load_dotenv, mask_addresses, mask_email
from .data_sources import DataError, MarketData, http_get, load_market_data
from .mailer import send_email
from .report import Report, build_report
from .strategy import MONTHLY, WEEKLY, RuleParams, build_bars, finalize, run_engine


@dataclass
class RunResult:
    report: Optional[Report]
    sent: bool
    skipped_reason: str = ""
    files: tuple = ()


_LOG_PATH: Optional[Path] = None      # --log-file / LOG_FILE: 예약 실행에서 화면 출력 대신 남길 로그 파일


def _emit(line: str, stream=None) -> None:
    out = stream or sys.stdout
    if out is not None:                # pythonw.exe(콘솔 없음)에서는 sys.stdout 이 None
        print(line, file=out, flush=True)
    if _LOG_PATH is not None:
        try:
            _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(_LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")
        except OSError:
            pass


def log(msg: str) -> None:
    _emit(msg)


def warn(msg: str) -> None:
    msg = mask_addresses(msg)                # 오류 문구에 섞인 메일 주소는 가립니다(공개 로그 대비)
    _emit(f"[경고] {msg}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        _emit(f"::warning::{msg}")


def error(msg: str) -> None:
    msg = mask_addresses(msg)
    _emit(f"[오류] {msg}", sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        _emit(f"::error::{msg}")


def _truncate(market: MarketData, as_of: date) -> MarketData:
    etfs = {k: v.truncate(as_of) for k, v in market.etfs.items()}
    return MarketData(etfs, market.vxn.truncate(as_of), list(market.notes))


def _recent_outlooks(history, res, skip: tuple, count: int = 15) -> list:
    """최근 며칠의 답(마지막이 오늘). 주·월 적립이면 마지막 판정일에 정한 답을 다음 판정일까지 씁니다."""
    judged = [b.d for b in res.bars if {WEEKLY: b.week_end, MONTHLY: b.month_end}.get(res.frequency, True)]
    return [outlook(history, judged[bisect_right(judged, s.d) - 1], skip) for s in res.snapshots[-count:]]


def _session_for(settings: Settings, now: datetime) -> cal.SessionInfo:
    session = cal.session_info(now)
    if settings.as_of is None:
        return session
    d = settings.as_of if cal.is_trading_day(settings.as_of) else cal.previous_trading_day(settings.as_of)
    if d > session.expected:
        # 아직 마감되지 않은 장(장중 가격)을 종가로 착각하지 않도록 마감된 최신 거래일로 낮춥니다.
        warn(f"--as-of {settings.as_of} 은 아직 마감되지 않았습니다. 마감된 최신 거래일 {session.expected} 기준으로 계산합니다.")
        d = session.expected
    return cal.SessionInfo(session.now_utc, session.now_et, session.now_kst, d, None, d, cal.next_trading_day(d))


def run(settings: Settings, now: Optional[datetime] = None, getter: Callable = http_get,
        sender: Callable = send_email, sleep: Callable = time.sleep) -> RunResult:
    now = now or datetime.now(cal.UTC)
    session = _session_for(settings, now)
    if settings.as_of:
        log(f"과거 시점 시험: {cal.fmt_ymd(session.expected)} 종가 기준으로 계산합니다.")
    else:
        log(f"실행 시각 {session.now_kst:%Y-%m-%d %H:%M} KST → 대상 미국 거래일 {cal.fmt_ymd(session.target)}"
            + (f" ({session.holiday} 휴장 → 직전 거래일 {cal.fmt_ymd(session.expected)})" if session.holiday else ""))
        if session.holiday and settings.holiday_email == "skip":
            log("HOLIDAY_EMAIL=skip: 미국 휴장 다음 날이라 메일을 보내지 않습니다.")
            return RunResult(None, False, f"미국 휴장({session.holiday})")

    end = session.now_utc.date()
    market = load_market_data(HISTORY_START, end, session.expected, getter, log)
    attempts = 0
    while (not settings.as_of and market.etfs["QQQ"].last_date < session.expected
           and attempts < settings.stale_retries):
        attempts += 1
        log(f"최신 종가({cal.fmt_md(session.expected)})가 아직 없습니다. {settings.stale_wait_seconds}초 뒤 다시 받습니다 "
            f"({attempts}/{settings.stale_retries}).")
        sleep(settings.stale_wait_seconds)
        market = load_market_data(HISTORY_START, end, session.expected, getter, log)
    market = _truncate(market, session.expected)
    history = read_history(market.etfs)                       # 오를 가능성은 받은 기록 전부(1999년부터)로 셉니다.
    start = session.expected - timedelta(days=int(365.25 * settings.history_years))
    market.etfs = {k: v.since(start) for k, v in market.etfs.items()}      # 지표 규칙(참고)은 최근 몇 년만 씁니다.

    warnings: list = []
    qqq = market.etfs["QQQ"]
    if qqq.last_date < session.expected:
        warnings.append(f"데이터 지연: {cal.fmt_md(session.expected)} 종가가 아직 반영되지 않아 "
                        f"{cal.fmt_md(qqq.last_date)} 종가 기준으로 계산했습니다.")
    for sym, s in market.etfs.items():
        if s.last_date != qqq.last_date:
            warnings.append(f"{sym} 최신 종가 날짜({cal.fmt_md(s.last_date)})가 QQQ({cal.fmt_md(qqq.last_date)})와 다릅니다.")
    if market.vxn.last_date < qqq.last_date:
        warnings.append(f"VXN 최신 종가({cal.fmt_md(market.vxn.last_date)})가 QQQ보다 늦어 직전 값으로 계산했습니다.")
    for w in warnings:
        warn(w)

    params = RuleParams()
    bars = build_bars(qqq, market.vxn, params)
    res = run_engine(bars, params, settings.frequency)
    rel = build_relationship(market.etfs, res.bar.vxn, settings.short_rate_pct)
    # TQQQ 비중 상한: 문서대로 '판정일 종가 기준' 평가액으로 판단하고, 그 주기 동안 같은 판단을 씁니다.
    holdings = compute_holdings(settings.holdings, market.etfs, settings.reserve_usd, settings.tqqq_weight_cap,
                                as_of=res.period.judge_date)
    final = finalize(res, cap_over=bool(holdings and holdings.over_cap))
    recent = _recent_outlooks(history, res, ("TQQQ",) if holdings and holdings.over_cap else ())
    report = build_report(settings, session, market, res, rel, holdings, warnings, final, recent)
    log(f"오늘의 답: {report.easy.title}")
    log(f"지표 규칙(참고): {res.state}, m={res.period.alloc.m:g}, 감액분={res.period.alloc.dest}, 선정={final.pick}"
        + (" (매수 보류·대기자금)" if final.hold else ""))

    files = write_outputs(settings.output_dir, res.bar.d, report)
    write_step_summary(report)
    if settings.dry_run:
        log(f"[DRY RUN] 메일은 보내지 않았습니다. 결과 파일: {files[0]}")
        return RunResult(report, False, "dry run", files)
    if sender is send_email:
        send_email(settings, report.subject, report.text, report.html, log=warn)   # 재시도 과정을 로그에 남김
    else:
        sender(settings, report.subject, report.text, report.html)
    log(f"메일 발송 완료: {report.subject} → {', '.join(mask_email(a) for a in settings.mail_to)}")
    return RunResult(report, True, "", files)


def write_outputs(folder: Path, d: date, report: Report) -> tuple:
    folder.mkdir(parents=True, exist_ok=True)
    stem = folder / d.isoformat()
    html_path, text_path, json_path = stem.with_suffix(".html"), stem.with_suffix(".txt"), stem.with_suffix(".json")
    contents = ((html_path, report.html), (text_path, report.text),
                (json_path, json.dumps(report.data, ensure_ascii=False, indent=2, default=str)))
    for path, text in contents:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:   # Path.write_text(newline=)는 3.10+ 전용
            fh.write(text)
    return html_path, text_path, json_path


def write_step_summary(report: Report) -> None:
    """GitHub Actions 실행 화면(Summary)에 핵심만 표시합니다.

    공개 저장소에서는 실행 화면이 누구에게나 보이므로 금액·보유 정보가 들어갈 수 있는 본문 전체는 싣지 않습니다.
    전체 본문은 메일과 실행 결과의 Artifacts(reports/)에서 확인하세요.
    """
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = [f"### {report.subject}", "", f"- {report.summary.headline}"]
    lines += [f"- {k}: {v}" for k, v in report.summary.lines]
    lines += [f"- ⚠ {w}" for w in report.warnings]
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def notify_failure(settings: Settings, error_text: str) -> None:
    """실행이 실패하면(메일 설정이 있을 때) 짧은 실패 안내 메일을 보냅니다."""
    if settings.dry_run or not (settings.mail_from and settings.mail_to and settings.smtp_password):
        return
    now = cal.to_kst(datetime.now(cal.UTC))
    subject = f"[TQQQ 신호] 실행 실패 {now:%m/%d %H:%M} KST — 오늘 판단을 만들지 못했습니다"
    text = (f"{subject}\n\n오류: {mask_addresses(error_text)}\n\n"
            "시세 출처(Yahoo·Nasdaq·Cboe)가 일시적으로 응답하지 않으면 생길 수 있습니다. "
            "GitHub Actions의 Run workflow 버튼(또는 로컬 실행)으로 다시 시도하거나 README의 문제 해결 항목을 확인하세요.")
    html_body = "<pre style=\"font-family:inherit;white-space:pre-wrap\">" + text.replace("&", "&amp;").replace("<", "&lt;") + "</pre>"
    try:
        send_email(settings, subject, text, html_body, attempts=2, log=warn)
        log("실패 안내 메일을 보냈습니다.")
    except (smtplib.SMTPException, OSError) as exc:
        warn(f"실패 안내 메일도 보내지 못했습니다: {exc}")


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m tqqq_signal",
                                 description="QQQ·QLD·TQQQ를 지금 사면 한 달 뒤 오를 가능성을 과거 기록에서 세어 메일로 보냅니다.")
    ap.add_argument("--dry-run", action="store_true", help="메일을 보내지 않고 reports/ 에 결과 파일만 만듭니다.")
    ap.add_argument("--as-of", type=date.fromisoformat, default=None, help="과거 날짜(YYYY-MM-DD) 종가 기준으로 시험합니다.")
    ap.add_argument("--frequency", choices=("daily", "weekly", "monthly"), default=None,
                    help="적립·판정 주기(기본: DCA_FREQUENCY 또는 daily).")
    ap.add_argument("--now", type=datetime.fromisoformat, default=None,
                    help="실행 시각을 흉내 냅니다(예: 2026-11-27T08:00+09:00). 휴장일 처리 시험용.")
    ap.add_argument("--no-wait", action="store_true", help="최신 종가가 없어도 기다리지 않습니다.")
    ap.add_argument("--output-dir", type=Path, default=None, help="결과 저장 폴더(기본: reports/).")
    ap.add_argument("--log-file", type=Path, default=None,
                    help="실행 기록을 덧붙일 파일(예: logs/tqqq-signal.log). 작업 스케줄러·cron 실행용.")
    ap.add_argument("--print", dest="print_text", action="store_true", help="텍스트 본문을 화면에 출력합니다.")
    return ap.parse_args(argv)


def main(argv: Optional[list] = None) -> int:
    global _LOG_PATH
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")      # Windows 콘솔에서도 한글이 깨지지 않도록
        except (AttributeError, ValueError):
            pass
    args = parse_args(argv)
    load_dotenv(ROOT / ".env")
    log_file = args.log_file or (Path(os.environ["LOG_FILE"]) if os.environ.get("LOG_FILE", "").strip() else None)
    _LOG_PATH = (log_file if log_file is None or log_file.is_absolute() else ROOT / log_file)
    settings: Optional[Settings] = None
    try:
        settings = Settings.from_env(
            dry_run=True if args.dry_run else None,
            as_of=args.as_of,
            frequency=args.frequency,
            output_dir=args.output_dir,
            stale_retries=0 if args.no_wait else None,
        )
        settings.check_mail()
        if args.now is not None and args.now.tzinfo is None:
            raise ConfigError("--now 에는 시간대를 함께 적으세요(예: 2026-11-27T08:00+09:00).")
        result = run(settings, now=args.now)
        if args.print_text and result.report is not None:
            _emit("\n" + result.report.text)
    except smtplib.SMTPAuthenticationError as exc:
        reply = exc.smtp_error.decode("utf-8", "replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        error(f"Gmail 로그인 거절({exc.smtp_code}): {' '.join(reply.split())[:160]} — 보내는 주소(MAIL_FROM)와 그 계정의 "
              "앱 비밀번호(GitHub Secret 이름 GMAIL_APP_PASSWORD, 16자리)가 맞는지 다시 등록하세요. "
              "같은 계정 정보로는 실패 안내 메일도 보낼 수 없어 보내지 않았습니다.")
        if settings is not None:
            error("확인용(값 자체는 표시하지 않음): " + _credential_shape(settings))
        return 1
    except ConfigError as exc:
        error(f"설정 오류: {exc}")
        # 선택 설정(HOLDINGS 등)만 잘못된 경우에도 메일 설정이 온전하면 실패 안내를 보냅니다.
        notify_failure(settings or _mail_only_settings(args), f"설정 오류: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - 예상 못 한 오류도 로그·실패 안내를 남깁니다.
        detail = f"{type(exc).__name__}: {exc}"
        error(detail)
        if not isinstance(exc, (DataError, smtplib.SMTPException)):
            _emit(mask_addresses(traceback.format_exc()), sys.stderr)
        notify_failure(settings or _mail_only_settings(args), detail)
        return 1
    return 0


def _credential_shape(settings: Settings) -> str:
    """로그인 실패 진단: 주소는 가리고, 비밀번호는 길이·형식만 알려 줍니다(Gmail 앱 비밀번호는 영문 소문자 16자)."""
    user = settings.smtp_username or settings.mail_from
    pw = settings.smtp_password
    if len(pw) == 16 and pw.isascii() and pw.isalpha() and pw.islower():
        shape = "영문 소문자 16자(앱 비밀번호 형식과 일치)"
    else:
        kinds = [name for name, ok in (("대문자", any(c.isupper() for c in pw)), ("숫자", any(c.isdigit() for c in pw)),
                                       ("기호", any(not c.isalnum() for c in pw)),
                                       ("영문 외 문자", any(not c.isascii() for c in pw))) if ok]
        shape = f"{len(pw)}자" + (f", {'·'.join(kinds)} 포함" if kinds else "") + " — 앱 비밀번호 형식(영문 소문자 16자)이 아님"
    domain_note = "" if user.lower().endswith("@gmail.com") else " (gmail.com 주소가 아님)"
    return f"로그인 주소 {mask_email(user)}{domain_note}, 비밀번호 {shape}"


def _mail_only_settings(args: argparse.Namespace) -> Settings:
    """다른 설정 값이 잘못됐을 때 실패 안내 메일만 보내기 위한 최소 설정."""
    return Settings(mail_from=env_str("MAIL_FROM"),
                    mail_to=[a.strip() for a in env_str("MAIL_TO").split(",") if a.strip()],
                    smtp_host=env_str("SMTP_HOST", "smtp.gmail.com"),
                    smtp_port=int(env_str("SMTP_PORT", "465")) if env_str("SMTP_PORT", "465").isdigit() else 465,
                    smtp_username=env_str("SMTP_USERNAME"),
                    smtp_password=env_str("SMTP_PASSWORD").replace(" ", ""),
                    dry_run=bool(args.dry_run) or env_bool("DRY_RUN", False))
