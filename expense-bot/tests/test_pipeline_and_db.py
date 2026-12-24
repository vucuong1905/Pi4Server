"""End-to-end async pipeline and SQLite summary tests with mocked LLM client."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from expense_bot.db.database import Database
from expense_bot.db.repo import ExpenseRepository
from expense_bot.mail.cleaner import RawEmailMessage, parse_raw_eml
from expense_bot.parser.models import LLMEmailExtraction, MerchantClassification
from expense_bot.parser.pipeline import ExpensePipeline

FIXTURES = Path(__file__).parent / "fixtures"


class MockLLMClient:
    """Deterministic fake LLM client tracking calls and captured prompts."""

    def __init__(self) -> None:
        self.categorize_calls: list[str] = []
        self.fallback_prompts: list[str] = []

    async def categorize_merchant(
        self,
        *,
        merchant_raw: str,
        amount_vnd: int,
        original_currency: str,
        tx_type: str,
    ) -> MerchantClassification | None:
        self.categorize_calls.append(merchant_raw)
        return MerchantClassification(
            merchant_clean="Phở Hà Nội",
            category="an_uong",
            pattern_key="QUAN PHO HA NOI",
        )

    async def parse_email_fallback(
        self,
        *,
        subject: str,
        masked_text: str,
    ) -> LLMEmailExtraction | None:
        self.fallback_prompts.append(masked_text)
        return LLMEmailExtraction(
            is_transaction=True,
            tx_code="777788889999",
            card_brand="JCB",
            card_last4="9999",
            tx_time_iso="2026-12-23T14:00:00+07:00",
            amount_vnd=120000,
            original_amount=120000.0,
            original_currency="VND",
            tx_type="purchase",
            merchant_raw="HIGHLANDS COFFEE TOWER",
            merchant_clean="Highlands Coffee",
            category="an_uong",
        )


def _vpbank_msg(msg_id: str, content: str, amount_str: str, tx_code: str) -> RawEmailMessage:
    tz = ZoneInfo("Asia/Ho_Chi_Minh")
    html = f"""
    <html><body>
    <p>Kính chào Quý Khách / Dear Mr/Ms.NGUYEN VAN A</p>
    <table>
      <tr><td><h5><b>{amount_str}</b></h5><p>Số tiền thay đổi / <span><em>Changed Amount</em></span></p></td></tr>
      <tr><td><h5><b>{content}</b></h5><p>Nội dung / <span><em>Transaction Content</em></span></p></td></tr>
      <tr><td><h5><b>23/12/2026 11:00:00</b></h5><p>Thời gian&nbsp;/<span><em>Time</em></span></p></td></tr>
    </table>
    <table>
      <tr><td><h5><b>25,000,000 VND</b></h5><p>Hạn mức còn lại / <span><em>Available Limit</em></span></p></td></tr>
      <tr><td><h5><b>JCB *9999</b></h5><p>Thẻ /<span><em> Card</em></span></p></td></tr>
      <tr><td><h5><b>{tx_code}</b></h5><p>Mã giao dịch / <span><em>Transaction Code</em></span></p></td></tr>
    </table>
    </body></html>
    """
    return RawEmailMessage(
        uid=1,
        message_id=msg_id,
        sender="VPBank <customercare@care.vpb.com.vn>",
        subject="VPBank xin thong bao bien dong so du The tin dung cua Quy khach",
        received_at=datetime(2026, 12, 23, 11, 0, tzinfo=tz),
        html_body=html,
        text_body="",
    )


async def test_hybrid_pipeline_rule_caching_and_pii_masking(tmp_path: Path) -> None:
    db = Database(tmp_path / "pipeline.db")
    await db.connect()
    try:
        repo = ExpenseRepository(db.conn)
        llm = MockLLMClient()
        pipeline = ExpensePipeline(repo, llm_client=llm)

        # 1. Known merchants hit default rules -> 0 LLM calls.
        gs25 = parse_raw_eml((FIXTURES / "vpbank_purchase_gs25.eml").read_bytes())
        wm = parse_raw_eml((FIXTURES / "vpbank_purchase_winmart.eml").read_bytes())
        assert (await pipeline.process_email(gs25)).status == "inserted"
        assert (await pipeline.process_email(wm)).status == "inserted"
        assert len(llm.categorize_calls) == 0

        # 2. Unknown merchant -> 1 LLM call + cached rule -> 2nd email uses 0 LLM calls.
        pho1 = _vpbank_msg("<pho-1@vpb>", "QUAN PHO HA NOI 88", "- 65,000 VND", "100000000001")
        pho2 = _vpbank_msg("<pho-2@vpb>", "QUAN PHO HA NOI 99", "- 70,000 VND", "100000000002")
        r_pho1 = await pipeline.process_email(pho1)
        r_pho2 = await pipeline.process_email(pho2)
        assert r_pho1.status == "inserted" and r_pho1.transaction["category"] == "an_uong"
        assert r_pho2.status == "inserted" and r_pho2.transaction["category"] == "an_uong"
        assert len(llm.categorize_calls) == 1

        # 3. Unrecognized HTML -> masks PII before calling parse_email_fallback.
        tz = ZoneInfo("Asia/Ho_Chi_Minh")
        weird_msg = RawEmailMessage(
            uid=99,
            message_id="<weird-1@care.vpb.com.vn>",
            sender="VPBank <customercare@care.vpb.com.vn>",
            subject="VPBank giao dich the khac mau",
            received_at=datetime(2026, 12, 23, 14, 0, tzinfo=tz),
            html_body=(
                "<html><body>"
                "<p>Dear Mr/Ms.NGUYEN VAN A</p>"
                "<p>Quý khách vừa giao dịch 120,000 VND tại HIGHLANDS COFFEE TOWER.</p>"
                "<p>Hạn mức còn lại: 24,800,000 VND</p>"
                "<p>Mã giao dịch: 777788889999</p>"
                "</body></html>"
            ),
            text_body="",
        )
        r_weird = await pipeline.process_email(weird_msg)
        assert r_weird.status == "inserted"
        assert len(llm.fallback_prompts) == 1
        prompt_sent = llm.fallback_prompts[0]
        assert "NGUYEN VAN A" not in prompt_sent
        assert "24,800,000" not in prompt_sent
        assert "777788889999" not in prompt_sent
        assert "[REDACTED_NAME]" in prompt_sent
        assert "[REDACTED_LIMIT]" in prompt_sent
        assert "[REDACTED_TX_CODE]" in prompt_sent

        # 4. Refund + card_payment + fee_interest + ignored summary math.
        refund = parse_raw_eml((FIXTURES / "vpbank_refund_google.eml").read_bytes())
        repay = parse_raw_eml((FIXTURES / "vpbank_card_payment.eml").read_bytes())
        promo = parse_raw_eml((FIXTURES / "vpbank_promo_ignored.eml").read_bytes())
        fee = _vpbank_msg("<fee-1@vpb>", "PHI THUONG NIEN THE", "- 50,000 VND", "100000000003")

        assert (await pipeline.process_email(refund)).status == "inserted"
        assert (await pipeline.process_email(repay)).status == "inserted"
        assert (await pipeline.process_email(promo)).status == "ignored"
        assert (await pipeline.process_email(fee)).status == "inserted"

        summary = await repo.get_summary_in_range(
            "2026-12-01T00:00:00+07:00",
            "2026-12-31T23:59:59+07:00",
        )
        # purchases: 14000 + 11500 + 65000 + 70000 + 120000 = 280500
        # fee: 50000
        # refund: 20000
        # card_payment (5000000) excluded!
        assert summary.total_purchase == 280500
        assert summary.total_fee == 50000
        assert summary.total_refund == 20000
        assert summary.net_spend == 310500
    finally:
        await db.close()


async def test_gemini_client_retries_transient_errors(monkeypatch) -> None:
    from expense_bot.parser.llm_client import GeminiLLMClient

    client = GeminiLLMClient(api_key="fake-key", retry_delays=(0.0, 0.0))

    attempts = 0

    def fake_503_then_ok(prompt: str, schema: type) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("503 UNAVAILABLE. high demand")
        return MerchantClassification(
            merchant_clean="Highlands Coffee",
            category="an_uong",
            pattern_key="HIGHLANDS",
        ).model_dump_json()

    monkeypatch.setattr(client, "_generate_json_sync", fake_503_then_ok)
    result = await client.categorize_merchant(
        merchant_raw="HIGHLANDS COFFEE",
        amount_vnd=55000,
        original_currency="VND",
        tx_type="purchase",
    )
    assert result is not None
    assert result.category == "an_uong"
    assert attempts == 2

    attempts_400 = 0

    def fake_400(prompt: str, schema: type) -> str:
        nonlocal attempts_400
        attempts_400 += 1
        raise RuntimeError("400 INVALID_ARGUMENT")

    monkeypatch.setattr(client, "_generate_json_sync", fake_400)
    res_400 = await client.parse_email_fallback(subject="Test", masked_text="body")
    assert res_400 is None
    assert attempts_400 == 1
