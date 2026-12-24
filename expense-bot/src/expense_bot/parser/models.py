"""Pydantic models for parsed transactions and flat Gemini structured outputs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

TxType = Literal["purchase", "refund", "card_payment", "fee_interest", "ignored"]


class ParsedTransaction(BaseModel):
    """Canonical transaction extracted from an email."""

    tx_code: str | None = None
    card_brand: str = ""
    card_last4: str = ""
    tx_time: datetime
    amount_vnd: int = 0
    original_amount: float | None = None
    original_currency: str = "VND"
    available_limit_vnd: int | None = None
    tx_type: TxType = "purchase"
    merchant_raw: str
    merchant_clean: str
    category: str = "khac"
    note: str = ""
    parse_tier: Literal["regex", "hybrid", "llm"] = "regex"


class ParseOutcome(BaseModel):
    """Stateless parse result used by CLI preview and tests."""

    status: Literal["parsed", "ignored", "failed"]
    parse_tier: str = "none"
    transaction: ParsedTransaction | None = None
    reason: str = ""


class MerchantClassification(BaseModel):
    """Flat structured output schema for Gemini merchant categorization."""

    merchant_clean: str = Field(
        description="Tên thương hiệu ngắn gọn, dễ đọc (ví dụ: Highlands Coffee, GS25, WinMart+)."
    )
    category: str = Field(
        description=(
            "Một trong các mã danh mục: an_uong, sieu_thi, di_chuyen, mua_sam, "
            "hoa_don, giai_tri, suc_khoe, phi_ngan_hang, khac."
        )
    )
    tx_type_override: str = Field(
        default="",
        description=(
            "Để trống nếu giữ nguyên loại giao dịch. Chỉ điền purchase, refund, "
            "card_payment, hoặc fee_interest nếu thật sự chắc chắn."
        ),
    )
    pattern_key: str = Field(
        default="",
        description=(
            "Chuỗi con viết HOA có trong merchant_raw để nhận diện lại lần sau "
            "(ít nhất 3 ký tự, ví dụ GS25, HIGHLANDS)."
        ),
    )


class LLMEmailExtraction(BaseModel):
    """Flat structured output schema for Gemini fallback email extraction."""

    is_transaction: bool = Field(
        description="True nếu email là biến động số dư hoặc giao dịch thẻ thực tế."
    )
    ignore_reason: str = Field(
        default="",
        description="Lý do bỏ qua nếu is_transaction=False (vd: quảng cáo, OTP, sao kê).",
    )
    tx_code: str = Field(default="", description="Mã giao dịch nếu có, ngược lại để trống.")
    card_brand: str = Field(default="", description="Mạng thẻ như JCB, VISA, MASTERCARD.")
    card_last4: str = Field(default="", description="4 chữ số cuối của thẻ nếu có.")
    tx_time_iso: str = Field(
        default="",
        description="Thời gian giao dịch dạng YYYY-MM-DDTHH:MM:SS theo giờ Việt Nam (+07:00).",
    )
    amount_vnd: int = Field(default=0, description="Số tiền VND nguyên dương.")
    original_amount: float = Field(default=0.0, description="Số tiền gốc dương nếu có ngoại tệ.")
    original_currency: str = Field(default="VND", description="Mã tiền tệ ISO 3 chữ cái.")
    tx_type: str = Field(
        default="purchase",
        description="Một trong: purchase, refund, card_payment, fee_interest.",
    )
    merchant_raw: str = Field(default="", description="Nội dung giao dịch gốc.")
    merchant_clean: str = Field(default="", description="Tên thương hiệu ngắn gọn.")
    category: str = Field(
        default="khac",
        description=(
            "Một trong: an_uong, sieu_thi, di_chuyen, mua_sam, "
            "hoa_don, giai_tri, suc_khoe, phi_ngan_hang, khac."
        ),
    )
