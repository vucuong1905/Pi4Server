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

_CATEGORY_GUIDE = "\n".join(f"- {c.key}: {c.label}" for c in CATEGORIES)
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


class GeminiLLMClient:
    """Google GenAI SDK wrapper using flat Pydantic response schemas."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        timeout: float = 25.0,
    ) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._timeout = timeout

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
        try:
            raw_json = await asyncio.wait_for(
                asyncio.to_thread(self._generate_json_sync, prompt, MerchantClassification),
                timeout=self._timeout,
            )
            result = MerchantClassification.model_validate_json(raw_json)
        except Exception as exc:
            logger.warning("Gemini categorize_merchant failed: %s", exc)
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
        try:
            raw_json = await asyncio.wait_for(
                asyncio.to_thread(self._generate_json_sync, prompt, LLMEmailExtraction),
                timeout=self._timeout,
            )
            result = LLMEmailExtraction.model_validate_json(raw_json)
        except Exception as exc:
            logger.warning("Gemini parse_email_fallback failed: %s", exc)
            return None

        if result.category not in VALID_CATEGORY_KEYS:
            result.category = "khac"
        if result.tx_type not in _VALID_TX_TYPES:
            result.tx_type = "purchase"
        return result
