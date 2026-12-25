"""Application settings loaded from environment / .env file."""

from __future__ import annotations

from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from expense_bot.spenders import SpenderInfo, build_spenders


class Settings(BaseSettings):
    """Runtime configuration for expense-bot."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telegram_bot_token: str = ""
    telegram_allowed_user_id: int = 0
    telegram_partner_user_id: int = 0
    telegram_report_chat_id: int = 0
    owner_primary_name: str = "Ốc"
    owner_partner_name: str = "Ếch"
    telegram_proxy_url: str = ""
    telegram_api_base_url: str = ""
    telegram_connect_timeout: float = 20.0

    gmail_email: str = ""
    gmail_app_password: str = ""
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    imap_folder: str = "VPBank-Expense"
    imap_idle_renew_seconds: int = 900
    imap_poll_fallback_seconds: int = 300
    imap_initial_lookback_days: int = 7

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    llm_enabled: bool = True

    timezone: str = "Asia/Ho_Chi_Minh"
    daily_report_time: str = "21:30"
    send_zero_spend_report: bool = True
    realtime_alert_max_age_minutes: int = 30
    default_statement_day: int = 26
    default_monthly_budget_vnd: int = 15_000_000

    database_path: Path = Path("data/expenses.db")
    log_level: str = "INFO"

    @field_validator("default_statement_day")
    @classmethod
    def _clamp_statement_day(cls, value: int) -> int:
        return max(1, min(28, value))

    @field_validator("gmail_app_password")
    @classmethod
    def _strip_app_password_spaces(cls, value: str) -> str:
        # Google displays 16-char App Passwords in groups of 4 separated by spaces.
        return value.replace(" ", "").strip()

    @field_validator("default_monthly_budget_vnd")
    @classmethod
    def _non_negative_budget(cls, value: int) -> int:
        return max(0, value)

    def parse_daily_report_time(self) -> tuple[int, int]:
        """Parse DAILY_REPORT_TIME ('HH:MM') into (hour, minute)."""
        parts = self.daily_report_time.strip().split(":")
        if len(parts) != 2:
            raise ValueError(
                f"DAILY_REPORT_TIME không hợp lệ: {self.daily_report_time!r} (đúng dạng HH:MM)"
            )
        try:
            hour, minute = int(parts[0]), int(parts[1])
        except ValueError as exc:
            raise ValueError(
                f"DAILY_REPORT_TIME không hợp lệ: {self.daily_report_time!r}"
            ) from exc
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(
                f"DAILY_REPORT_TIME ngoài phạm vi 00:00-23:59: {self.daily_report_time!r}"
            )
        return hour, minute

    def validate_for_imap(self) -> None:
        """Ensure Gmail IMAP credentials are present."""
        missing: list[str] = []
        if not self.gmail_email.strip():
            missing.append("GMAIL_EMAIL")
        if not self.gmail_app_password.strip():
            missing.append("GMAIL_APP_PASSWORD")
        if missing:
            raise ValueError("Thiếu biến môi trường cho Gmail IMAP: " + ", ".join(missing))

    def validate_for_bot(self) -> None:
        """Ensure all required variables for running the Telegram bot are configured."""
        missing: list[str] = []
        if not self.telegram_bot_token.strip():
            missing.append("TELEGRAM_BOT_TOKEN")
        if self.telegram_allowed_user_id <= 0:
            missing.append("TELEGRAM_ALLOWED_USER_ID")
        if not self.gmail_email.strip():
            missing.append("GMAIL_EMAIL")
        if not self.gmail_app_password.strip():
            missing.append("GMAIL_APP_PASSWORD")
        if missing:
            raise ValueError(
                "Thiếu biến môi trường bắt buộc trong .env: " + ", ".join(missing)
            )
        self.parse_daily_report_time()

    def normalized_telegram_base_url(self) -> str | None:
        """Normalize custom Telegram Bot API base URL to end with '/bot'."""
        raw = self.telegram_api_base_url.strip()
        if not raw:
            return None
        cleaned = raw.rstrip("/")
        if not cleaned.endswith("/bot"):
            cleaned = f"{cleaned}/bot"
        return cleaned

    def get_allowed_user_ids(self) -> set[int]:
        """Return all authorized Telegram user IDs (primary + optional partner)."""
        ids: set[int] = set()
        if self.telegram_allowed_user_id > 0:
            ids.add(int(self.telegram_allowed_user_id))
        if self.telegram_partner_user_id > 0:
            ids.add(int(self.telegram_partner_user_id))
        return ids

    def get_notification_chat_ids(self) -> list[int]:
        """Return destination chat IDs: shared group if set, else configured user DMs."""
        if self.telegram_report_chat_id != 0:
            return [int(self.telegram_report_chat_id)]
        targets: list[int] = []
        for uid in (self.telegram_allowed_user_id, self.telegram_partner_user_id):
            if uid > 0 and uid not in targets:
                targets.append(int(uid))
        return targets

    def get_spenders(self) -> dict[str, SpenderInfo]:
        """Return spender display metadata configured with nicknames."""
        return build_spenders(self.owner_primary_name, self.owner_partner_name)
