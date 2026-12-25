"""Tier-2 Gemini API client for merchant categorization and fallback email parsing."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from google import genai
from google.genai import types

from expense_bot.categories import CATEGORIES, VALID_CATEGORY_KEYS
from expense_bot.parser.models import LLMEmailExtraction, MerchantClassification

logger = logging.getLogger(__name__)

_CATEGORY_GUIDE = "\n".join(
    f"- {c.key}: {c.label}" + (f" — {c.description}" if c.description else "")
    for c in CATEGORIES
)
_VALID_TX_TYPES = frozenset({"purchase", "refund", "card_payment", "fee_interest"})


class LLMClient(Protocol):
    """Protocol for Tier-2 LLM categorization and extraction adapters."""

    async def categorize_merchant(
        self,
        *,
        merchant_raw: str,
        amount_vnd: int,
        original_currency: str,
        tx_type: str,
    ) -> MerchantClassification | None: ...

    async def parse_email_fallback(
        self,
        *,
        subject: str,
        masked_text: str,
    ) -> LLMEmailExtraction | None: ...


_TRANSIENT_ERROR_MARKERS = ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED")


class GeminiLLMClient:
    """Google GenAI SDK wrapper using flat Pydantic response schemas."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        timeout: float = 25.0,
        retry_delays: tuple[float, ...] = (2.0, 5.0),
    ) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._timeout = timeout
        self._retry_delays = retry_delays

    def _generate_json_sync(self, prompt: str, schema: type) -> str:
        response = self._client.models.generate_content(
            model=self._model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                temperature=0.0,
            ),
        )
        return response.text or ""

    async def _generate_json_with_retry(self, prompt: str, schema: type, op_name: str) -> str | None:
        total_attempts = 1 + len(self._retry_delays)
        for attempt in range(total_attempts):
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._generate_json_sync, prompt, schema),
                    timeout=self._timeout,
                )
            except Exception as exc:
                err_text = str(exc)
                is_transient = any(marker in err_text for marker in _TRANSIENT_ERROR_MARKERS)
                if is_transient and attempt < len(self._retry_delays):
                    delay = self._retry_delays[attempt]
                    logger.warning(
                        "Gemini %s transient error (attempt %d/%d), retrying in %.1fs: %s",
                        op_name,
                        attempt + 1,
                        total_attempts,
                        delay,
                        exc,
                    )
                    await asyncio.sleep(delay)
                    continue
                logger.warning("Gemini %s failed: %s", op_name, exc)
                return None
        return None

    async def categorize_merchant(
        self,
        *,
        merchant_raw: str,
        amount_vnd: int,
        original_currency: str,
        tx_type: str,
    ) -> MerchantClassification | None:
        prompt = (
            "Bạn là trợ lý phân loại chi tiêu thẻ tín dụng tại Việt Nam.\n"
            f"Danh mục hợp lệ:\n{_CATEGORY_GUIDE}\n\n"
            f"Thông tin giao dịch:\n"
            f"- Nội dung gốc (merchant_raw): {merchant_raw}\n"
            f"- Số tiền: {amount_vnd} {original_currency}\n"
            f"- Loại giao dịch hiện tại: {tx_type}\n\n"
            "Hãy trả về tên merchant sạch dễ đọc, chọn đúng 1 category key ở trên, "
            "và gợi ý pattern_key (chuỗi con VIẾT HOA có mặt trong merchant_raw để nhận diện lại)."
        )
        raw_json = await self._generate_json_with_retry(
            prompt, MerchantClassification, "categorize_merchant"
        )
        if raw_json is None:
            return None
        try:
            result = MerchantClassification.model_validate_json(raw_json)
        except Exception as exc:
            logger.warning("Gemini categorize_merchant invalid JSON: %s", exc)
            return None

        if result.category not in VALID_CATEGORY_KEYS:
            result.category = "khac"
        if result.tx_type_override and result.tx_type_override not in _VALID_TX_TYPES:
            result.tx_type_override = ""
        return result

    async def parse_email_fallback(
        self,
        *,
        subject: str,
        masked_text: str,
    ) -> LLMEmailExtraction | None:
        prompt = (
            "Bạn là trợ lý trích xuất giao dịch từ email ngân hàng Việt Nam (đã ẩn PII).\n"
            f"Danh mục hợp lệ:\n{_CATEGORY_GUIDE}\n\n"
            f"Tiêu đề email: {subject}\n"
            f"Nội dung email (đã ẩn thông tin cá nhân):\n{masked_text[:4000]}\n\n"
            "Nếu đây KHÔNG phải giao dịch thẻ/biến động số dư thực tế (ví dụ OTP, quảng cáo, sao kê), "
            "trả về is_transaction=false."
        )
        raw_json = await self._generate_json_with_retry(
            prompt, LLMEmailExtraction, "parse_email_fallback"
        )
        if raw_json is None:
            return None
        try:
            result = LLMEmailExtraction.model_validate_json(raw_json)
        except Exception as exc:
            logger.warning("Gemini parse_email_fallback invalid JSON: %s", exc)
            return None

        if result.category not in VALID_CATEGORY_KEYS:
            result.category = "khac"
        if result.tx_type not in _VALID_TX_TYPES:
            result.tx_type = "purchase"
        return result
