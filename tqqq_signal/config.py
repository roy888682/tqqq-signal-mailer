"""설정: 환경 변수(GitHub Actions Secrets·Variables) 또는 로컬 .env 파일에서 읽습니다.

이메일 주소·앱 비밀번호 같은 개인 정보는 코드에 넣지 않고 반드시 환경 변수로만 받습니다.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from .strategy import FREQUENCIES

ROOT = Path(__file__).resolve().parent.parent
EMAIL_RE = re.compile(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+")


class ConfigError(ValueError):
    """설정 값이 없거나 형식이 잘못되었을 때."""


def load_dotenv(path: Path) -> None:
    """KEY=VALUE 형식의 .env 파일을 읽어 환경 변수로 등록합니다(이미 있는 값은 유지)."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if value[:1] in ("\"", "'") and value.find(value[0], 1) > 0:
            value = value[1:value.find(value[0], 1)]          # 따옴표 안만 쓰고 뒤의 주석은 버림
        elif " #" in value:                                    # 값 뒤에 붙인 주석 제거
            value = value.split(" #", 1)[0].rstrip()
        if key and not os.environ.get(key):
            os.environ[key] = value


def env_str(name: str, default: str = "") -> str:
    value = os.environ.get(name, "").strip()
    return value or default      # GitHub Actions 에서 등록하지 않은 Secret 은 빈 문자열로 들어옵니다.


def env_bool(name: str, default: bool) -> bool:
    value = env_str(name).lower()
    return default if not value else value in {"1", "true", "yes", "y", "on"}


def env_int(name: str, default: int) -> int:
    value = env_str(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 값은 정수여야 합니다: {value!r}") from exc


def env_float(name: str, default: Optional[float]) -> Optional[float]:
    value = env_str(name).replace(",", "").replace("_", "")
    if not value:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 값은 숫자여야 합니다: {value!r}") from exc


def parse_holdings(text: str) -> dict:
    """'QQQ=10, QLD=20, TQQQ=35.5' 또는 'QQQ:10,...' → {'QQQ': 10.0, ...}"""
    out: dict = {}
    for part in re.split(r"[,;]+", text.strip()):
        if not part.strip():
            continue
        m = re.fullmatch(r"(QQQ|QLD|TQQQ)\s*[:=]\s*([0-9]*\.?[0-9]+)", part.strip(), re.IGNORECASE)
        if not m:
            raise ConfigError(f"HOLDINGS 형식이 잘못되었습니다: {part!r} (예: QQQ=10,QLD=20,TQQQ=35)")
        out[m.group(1).upper()] = float(m.group(2))
    return out


def money(x: float, unit: str) -> str:
    """CURRENCY 설정에 맞춘 금액 표시."""
    if unit in ("원", "KRW", "₩"):
        return f"{x:,.0f}원"
    if unit in ("$", "USD", "달러"):
        return f"${x:,.2f}"
    return f"{x:,.2f} {unit}"


ADDRESS_RE = re.compile(r"([A-Za-z0-9._%+\-]{1,2})[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")


def mask_addresses(text: str) -> str:
    """문장 안의 모든 메일 주소를 ab***@example.com 형태로 가립니다(로그·오류 메시지용)."""
    return ADDRESS_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", str(text))


def mask_email(addr: str) -> str:
    """로그용: ab***@example.com (여러 주소가 섞여 있어도 모두 가림)"""
    masked = mask_addresses(addr)
    return masked if masked != addr else "***"


@dataclass
class Settings:
    mail_from: str = ""
    mail_to: list = field(default_factory=list)
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_username: str = ""
    smtp_password: str = ""
    sender_name: str = "TQQQ 매수 신호"
    dry_run: bool = False
    frequency: str = "daily"
    history_years: int = 10
    dca_amount: Optional[float] = None          # 적립 기준액 B(선택, 금액 표시용)
    currency: str = "원"
    reserve_balance: Optional[float] = None     # 현재 대기자금 잔액(선택, 같은 통화)
    holdings: dict = field(default_factory=dict)  # 보유 수량(선택, TQQQ 비중 상한 점검용)
    reserve_usd: float = 0.0                    # 비중 계산용 대기자금(달러)
    tqqq_weight_cap: Optional[float] = None     # TQQQ 비중 상한(0~1, 선택)
    short_rate_pct: float = 3.9                 # 차입비용 계산용 단기금리(%)
    holiday_email: str = "notify"               # 미국 휴장 다음 날: notify(안내 메일) | skip(보내지 않음)
    stale_retries: int = 2                      # 최신 종가가 아직 없을 때 다시 받는 횟수
    stale_wait_seconds: int = 300               # 다시 받기 전 대기 시간(초)
    output_dir: Path = ROOT / "reports"
    as_of: Optional[date] = None

    @classmethod
    def from_env(cls, **overrides) -> "Settings":
        as_of_text = env_str("AS_OF")
        try:
            as_of = date.fromisoformat(as_of_text) if as_of_text else None
        except ValueError as exc:
            raise ConfigError(f"AS_OF 는 YYYY-MM-DD 형식이어야 합니다: {as_of_text!r}") from exc
        cap = env_float("TQQQ_WEIGHT_CAP", None)
        if cap is not None and cap > 1:
            cap = cap / 100.0                   # 1 초과는 퍼센트(20 → 20%), 1 이하는 비율(0.2 → 20%)
        s = cls(
            mail_from=env_str("MAIL_FROM"),
            mail_to=[a.strip() for a in env_str("MAIL_TO").split(",") if a.strip()],
            smtp_host=env_str("SMTP_HOST", "smtp.gmail.com"),
            smtp_port=env_int("SMTP_PORT", 465),
            smtp_username=env_str("SMTP_USERNAME"),
            # Gmail 앱 비밀번호는 'abcd efgh ijkl mnop' 처럼 공백과 함께 표시되므로 공백을 지웁니다.
            smtp_password=env_str("SMTP_PASSWORD").replace(" ", ""),
            sender_name=env_str("SENDER_NAME", "TQQQ 매수 신호"),
            dry_run=env_bool("DRY_RUN", False),
            frequency=env_str("DCA_FREQUENCY", "daily").lower(),
            history_years=env_int("HISTORY_YEARS", 10),
            dca_amount=env_float("DCA_AMOUNT", None),
            currency=env_str("CURRENCY", "원"),
            reserve_balance=env_float("RESERVE_BALANCE", None),
            holdings=parse_holdings(env_str("HOLDINGS")),
            reserve_usd=env_float("RESERVE_USD", 0.0) or 0.0,
            tqqq_weight_cap=cap,
            short_rate_pct=env_float("SHORT_RATE_PCT", 3.9),
            holiday_email=env_str("HOLIDAY_EMAIL", "notify").lower(),
            stale_retries=env_int("STALE_RETRIES", 2),
            stale_wait_seconds=env_int("STALE_WAIT_SECONDS", 300),
            output_dir=ROOT / env_str("REPORT_DIR", "reports"),
            as_of=as_of,
        )
        for key, value in overrides.items():
            if value is not None:
                setattr(s, key, value)
        s.validate()
        return s

    def validate(self) -> None:
        if self.frequency not in FREQUENCIES:
            raise ConfigError(f"DCA_FREQUENCY 는 daily·weekly·monthly 중 하나여야 합니다: {self.frequency!r}")
        if self.holiday_email not in ("notify", "skip"):
            raise ConfigError(f"HOLIDAY_EMAIL 은 notify 또는 skip 이어야 합니다: {self.holiday_email!r}")
        if not 2 <= self.history_years <= 30:
            raise ConfigError("HISTORY_YEARS 는 2~30 사이여야 합니다(기본 10).")
        if self.tqqq_weight_cap is not None and not 0 < self.tqqq_weight_cap <= 1:
            raise ConfigError("TQQQ_WEIGHT_CAP 은 비율(0 초과 1 이하, 0.2 = 20%) 또는 퍼센트(1 초과 100 이하, 20 = 20%)로 적으세요.")
        if self.dca_amount is not None and self.dca_amount <= 0:
            raise ConfigError("DCA_AMOUNT 는 0보다 커야 합니다.")

    def check_mail(self) -> None:
        """메일 발송에 필요한 값 확인(dry run 에서는 생략)."""
        if self.dry_run:
            return
        required = (("MAIL_FROM", self.mail_from), ("MAIL_TO", self.mail_to),
                    ("SMTP_PASSWORD (GitHub Secret 이름: GMAIL_APP_PASSWORD)", self.smtp_password))
        missing = [name for name, value in required if not value]
        if missing:
            raise ConfigError("메일 발송에 필요한 설정이 없습니다: " + ", ".join(missing)
                              + " — README.md 의 'Secrets 등록' 단계를 확인하세요.")
        bad = [a for a in [self.mail_from, *self.mail_to] if not EMAIL_RE.fullmatch(a)]
        if bad:
            raise ConfigError("이메일 주소 형식이 올바르지 않습니다: " + ", ".join(mask_email(b) for b in bad))
