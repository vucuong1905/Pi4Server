"""VPBank Z JCB credit card cashback calculation engine (terms 10/2026)."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CashbackRule:
    """Cashback rate and per-cycle cap for a qualifying category."""

    category_key: str
    rate_pct: int
    cap_vnd: int


    @property
    def spend_cap_vnd(self) -> int:
        """Minimum eligible spend needed to reach cap_vnd at rate_pct."""
        return math.ceil(self.cap_vnd * 100 / self.rate_pct)


VPBANK_Z_JCB_RULES: dict[str, CashbackRule] = {
    "an_uong": CashbackRule("an_uong", rate_pct=15, cap_vnd=500_000),
    "di_chuyen": CashbackRule("di_chuyen", rate_pct=15, cap_vnd=500_000),
    "giai_tri": CashbackRule("giai_tri", rate_pct=15, cap_vnd=500_000),
}
TOTAL_CYCLE_CAP_VND = 1_000_000
REDEEM_MINIMUM_VND = 500_000
DEFAULT_CATEGORY_SPEND_LIMITS_VND: dict[str, int] = {
    k: r.spend_cap_vnd for k, r in VPBANK_Z_JCB_RULES.items()
}
TOTAL_CYCLE_SPEND_CAP_VND = math.ceil(TOTAL_CYCLE_CAP_VND * 100 / 15)
CATEGORY_LIMIT_WARNING_PCT = 80

_CASHBACK_CATEGORY_ALIASES: dict[str, str] = {
    "AN UONG": "an_uong",
    "ANUONG": "an_uong",
    "AN": "an_uong",
    "EAT": "an_uong",
    "FOOD": "an_uong",
    "CAFE": "an_uong",
    "DI CHUYEN": "di_chuyen",
    "DICHUYEN": "di_chuyen",
    "DI": "di_chuyen",
    "DAT DO AN": "di_chuyen",
    "DI CHUYEN DAT DO AN": "di_chuyen",
    "GRAB": "di_chuyen",
    "TRANSPORT": "di_chuyen",
    "GIAI TRI": "giai_tri",
    "GIAITRI": "giai_tri",
    "GIAI": "giai_tri",
    "FITNESS": "giai_tri",
    "GYM": "giai_tri",
    "GIAI TRI FITNESS": "giai_tri",
    "ENTERTAINMENT": "giai_tri",
}

_EXCLUDED_MERCHANT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pat, re.IGNORECASE)
    for pat in (
        r"\bMOMO\b",
        r"VI\s*MOMO",
        r"ZALO\s*PAY",
        r"\bZALOPAY\b",
        r"\bVNPAY\b",
        r"VN\s*PAY",
        r"VTC\s*PAY",
        r"\bVTCPAY\b",
        r"NGAN\s*LUONG",
        r"\bALEPAY\b",
        r"VPBANK\s*NEO",
        r"\bPAYPAL\b",
        r"\bSKRILL\b",
        r"\bFOREX\b",
        r"RUT\s*TIEN",
        r"CASH\s*ADVANCE",
        r"TRA\s*GOP",
        r"\bTHUE\b",
    )
)


@dataclass(frozen=True)
class CategoryCashback:
    """Computed cashback metrics for one qualifying category."""

    category_key: str
    rate_pct: int
    cap_vnd: int
    eligible_spend_vnd: int
    excluded_spend_vnd: int
    raw_cashback_vnd: int
    capped_cashback_vnd: int
    remaining_cap_vnd: int
    remaining_spend_to_cap_vnd: int
    cashback_spend_cap_vnd: int
    spend_limit_vnd: int
    spend_limit_pct: int
    remaining_spend_limit_vnd: int
    over_spend_limit_vnd: int
    limit_status: str


@dataclass(frozen=True)
class CashbackSummary:
    """Aggregated cashback breakdown across a billing cycle or window."""

    by_category: dict[str, CategoryCashback]
    sum_category_cashback_vnd: int
    total_cashback_vnd: int
    total_cap_vnd: int
    total_remaining_cap_vnd: int
    excluded_tx_count: int
    excluded_spend_vnd: int
    reached_redeem_min: bool
    total_eligible_spend_vnd: int
    total_spend_cap_vnd: int
    total_remaining_spend_to_cap_vnd: int


@dataclass(frozen=True)
class TxCashbackEstimate:
    """Estimated marginal cashback for a single transaction."""

    amount_vnd: int
    rate_pct: int
    eligible: bool
    reason: str = ""


def _normalize_text(text: str) -> str:
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", replaced)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).upper()


def parse_cashback_category_alias(raw: str) -> str | None:
    """Resolve user-supplied Vietnamese/English cashback category alias to category key."""
    norm = _normalize_text(raw or "")
    cleaned = re.sub(r"[\s_\-&]+", " ", norm).strip()
    if not cleaned:
        return None
    return _CASHBACK_CATEGORY_ALIASES.get(cleaned)


def is_excluded_merchant(merchant_raw: str) -> bool:
    """Return True if merchant matches an excluded e-wallet, gateway, cash, or tax pattern."""
    norm = _normalize_text(merchant_raw or "")
    if not norm:
        return False
    return any(pat.search(norm) for pat in _EXCLUDED_MERCHANT_PATTERNS)


def check_tx_eligibility(tx: dict[str, Any]) -> tuple[bool, str]:
    """Check whether a transaction qualifies under VPBank Z JCB cashback terms."""
    if tx.get("is_manual"):
        return False, "giao dịch tiền mặt / nhập tay"
    tx_type = str(tx.get("tx_type") or "purchase")
    if tx_type == "ignored":
        return False, "đã bỏ qua khỏi chi tiêu"
    if tx_type == "card_payment":
        return False, "thanh toán dư nợ thẻ"
    if tx_type == "fee_interest":
        return False, "phí / lãi ngân hàng"

    merchant_raw = str(tx.get("merchant_raw") or tx.get("merchant_clean") or "")
    if is_excluded_merchant(merchant_raw):
        return False, "ví điện tử / giao dịch loại trừ theo thể lệ"

    cat_key = str(tx.get("category") or "khac")
    if cat_key not in VPBANK_Z_JCB_RULES:
        return False, "danh mục 0% hoàn tiền"

    if tx_type == "refund":
        return True, "refund"
    return True, "eligible"


def _round_rate_vnd(amount_vnd: int, rate_pct: int) -> int:
    if amount_vnd <= 0 or rate_pct <= 0:
        return 0
    return (amount_vnd * rate_pct + 50) // 100


def _fmt_vnd_plain(amount: int) -> str:
    return f"{abs(int(amount)):,}".replace(",", ".") + "đ"


def calculate_cashback_summary(
    transactions: list[dict[str, Any]],
    *,
    apply_caps: bool = True,
    category_limits: dict[str, int] | None = None,
) -> CashbackSummary:
    """Compute VPBank Z JCB cashback breakdown across a list of transactions."""
    purchases: dict[str, int] = {k: 0 for k in VPBANK_Z_JCB_RULES}
    refunds: dict[str, int] = {k: 0 for k in VPBANK_Z_JCB_RULES}
    excluded_by_cat: dict[str, int] = {k: 0 for k in VPBANK_Z_JCB_RULES}
    excluded_tx_count = 0
    excluded_spend_vnd = 0

    for tx in transactions:
        tx_type = str(tx.get("tx_type") or "purchase")
        amount = int(tx.get("amount_vnd") or 0)
        cat_key = str(tx.get("category") or "khac")

        if tx_type in ("ignored", "card_payment"):
            continue

        eligible, reason = check_tx_eligibility(tx)
        if eligible:
            if tx_type == "refund":
                refunds[cat_key] += amount
            elif tx_type == "purchase":
                purchases[cat_key] += amount
        else:
            # Count transactions explicitly excluded by card terms (manual, e-wallet/NEO, fee_interest).
            if amount > 0 and reason != "danh mục 0% hoàn tiền":
                excluded_tx_count += 1
                excluded_spend_vnd += amount
                if cat_key in excluded_by_cat:
                    excluded_by_cat[cat_key] += amount

    by_category: dict[str, CategoryCashback] = {}
    sum_cat_cashback = 0
    total_eligible_spend = 0
    for cat_key, rule in VPBANK_Z_JCB_RULES.items():
        eligible_spend = max(0, purchases[cat_key] - refunds[cat_key])
        total_eligible_spend += eligible_spend
        raw_cb = _round_rate_vnd(eligible_spend, rule.rate_pct)
        capped_cb = min(raw_cb, rule.cap_vnd) if apply_caps else raw_cb
        remaining_cap = max(0, rule.cap_vnd - min(raw_cb, rule.cap_vnd))
        remaining_spend = (
            math.ceil(remaining_cap * 100 / rule.rate_pct) if remaining_cap > 0 else 0
        )
        cashback_spend_cap = rule.spend_cap_vnd
        override = category_limits.get(cat_key) if category_limits else None
        spend_limit = override if (override is not None and override > 0) else cashback_spend_cap
        spend_limit_pct = int(round((eligible_spend / spend_limit) * 100)) if spend_limit > 0 else 0
        over_spend_limit = max(0, eligible_spend - spend_limit)
        remaining_spend_limit = max(0, spend_limit - eligible_spend)
        if over_spend_limit > 0:
            limit_status = "exceeded"
        elif eligible_spend >= spend_limit or (
            spend_limit == cashback_spend_cap and remaining_cap == 0 and capped_cb > 0
        ):
            limit_status = "reached"
            remaining_spend_limit = 0
        elif spend_limit > 0 and eligible_spend * 100 >= spend_limit * CATEGORY_LIMIT_WARNING_PCT:
            limit_status = "warning"
        else:
            limit_status = "ok"

        by_category[cat_key] = CategoryCashback(
            category_key=cat_key,
            rate_pct=rule.rate_pct,
            cap_vnd=rule.cap_vnd,
            eligible_spend_vnd=eligible_spend,
            excluded_spend_vnd=excluded_by_cat[cat_key],
            raw_cashback_vnd=raw_cb,
            capped_cashback_vnd=capped_cb,
            remaining_cap_vnd=remaining_cap,
            remaining_spend_to_cap_vnd=remaining_spend,
            cashback_spend_cap_vnd=cashback_spend_cap,
            spend_limit_vnd=spend_limit,
            spend_limit_pct=spend_limit_pct,
            remaining_spend_limit_vnd=remaining_spend_limit,
            over_spend_limit_vnd=over_spend_limit,
            limit_status=limit_status,
        )
        sum_cat_cashback += capped_cb

    total_cashback = min(sum_cat_cashback, TOTAL_CYCLE_CAP_VND) if apply_caps else sum_cat_cashback
    total_remaining_cap = max(0, TOTAL_CYCLE_CAP_VND - min(sum_cat_cashback, TOTAL_CYCLE_CAP_VND))
    total_remaining_spend = (
        math.ceil(total_remaining_cap * 100 / 15) if total_remaining_cap > 0 else 0
    )

    return CashbackSummary(
        by_category=by_category,
        sum_category_cashback_vnd=sum_cat_cashback,
        total_cashback_vnd=total_cashback,
        total_cap_vnd=TOTAL_CYCLE_CAP_VND,
        total_remaining_cap_vnd=total_remaining_cap,
        excluded_tx_count=excluded_tx_count,
        excluded_spend_vnd=excluded_spend_vnd,
        reached_redeem_min=total_cashback >= REDEEM_MINIMUM_VND,
        total_eligible_spend_vnd=total_eligible_spend,
        total_spend_cap_vnd=TOTAL_CYCLE_SPEND_CAP_VND,
        total_remaining_spend_to_cap_vnd=total_remaining_spend,
    )


def estimate_tx_cashback(
    tx: dict[str, Any],
    cycle_transactions: list[dict[str, Any]] | None = None,
) -> TxCashbackEstimate:
    """Estimate marginal cashback earned by a single transaction within a billing cycle."""
    eligible, reason = check_tx_eligibility(tx)
    if not eligible:
        return TxCashbackEstimate(amount_vnd=0, rate_pct=0, eligible=False, reason=reason)

    cat_key = str(tx.get("category") or "khac")
    rule = VPBANK_Z_JCB_RULES[cat_key]
    tx_type = str(tx.get("tx_type") or "purchase")

    if tx_type == "refund":
        return TxCashbackEstimate(
            amount_vnd=0,
            rate_pct=rule.rate_pct,
            eligible=True,
            reason="trừ ngược doanh số xét hoàn kỳ này",
        )

    amount = int(tx.get("amount_vnd") or 0)
    if amount <= 0:
        return TxCashbackEstimate(
            amount_vnd=0,
            rate_pct=rule.rate_pct,
            eligible=True,
            reason="chưa có số tiền VND quy đổi",
        )

    if cycle_transactions is None:
        est = min(_round_rate_vnd(amount, rule.rate_pct), rule.cap_vnd)
        return TxCashbackEstimate(amount_vnd=est, rate_pct=rule.rate_pct, eligible=True)

    tx_id = tx.get("id")
    if tx_id is not None and any(t.get("id") == tx_id for t in cycle_transactions):
        without_list = [t for t in cycle_transactions if t.get("id") != tx_id]
        with_list = [tx if t.get("id") == tx_id else t for t in cycle_transactions]
    else:
        without_list = list(cycle_transactions)
        with_list = [*cycle_transactions, tx]

    before = calculate_cashback_summary(without_list)
    after = calculate_cashback_summary(with_list)
    marginal = max(0, after.total_cashback_vnd - before.total_cashback_vnd)
    if marginal == 0:
        if before.by_category[cat_key].remaining_cap_vnd == 0:
            return TxCashbackEstimate(
                amount_vnd=0,
                rate_pct=rule.rate_pct,
                eligible=True,
                reason=f"đã chạm trần danh mục {_fmt_vnd_plain(rule.cap_vnd)}",
            )
        return TxCashbackEstimate(
            amount_vnd=0,
            rate_pct=rule.rate_pct,
            eligible=True,
            reason=f"đã chạm trần kỳ sao kê {_fmt_vnd_plain(TOTAL_CYCLE_CAP_VND)}",
        )
    return TxCashbackEstimate(amount_vnd=marginal, rate_pct=rule.rate_pct, eligible=True)
