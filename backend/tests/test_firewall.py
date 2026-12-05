from app.models import PolicyDecision, TenantPolicy
from app.security.firewall import PolicyFirewall, compute_approval_hash
from app.security.receipt54fz import build_54fz_receipt


def _valid_refund_args(amount: float = 1000.0) -> dict:
    return {
        "payment_id": "2ee10001-000f-5000-a000-111111111111",
        "amount": {"value": f"{amount:.2f}", "currency": "RUB"},
        "description": "Возврат по заказу",
        "receipt": build_54fz_receipt(
            customer_email="buyer@example.com",
            item_description="Билет на концерт",
            amount_rub=amount,
        ),
    }


def test_read_only_tools_auto_allowed() -> None:
    fw = PolicyFirewall()
    verdict = fw.evaluate(
        tenant_id="t1",
        policy=TenantPolicy(),
        tool_name="get_payments",
        arguments={"limit": 10},
    )
    assert verdict.decision == PolicyDecision.AUTO_ALLOW
    assert verdict.risk_level == "low"


def test_clean_small_refund_auto_allowed() -> None:
    fw = PolicyFirewall()
    verdict = fw.evaluate(
        tenant_id="t1",
        policy=TenantPolicy(auto_refund_limit_rub=1500.0, daily_auto_cap_rub=10000.0),
        tool_name="create_refund",
        arguments=_valid_refund_args(990.0),
        amount_rub=990.0,
        payment_status="succeeded",
        payment_amount_rub=990.0,
        prior_refunded_rub=0.0,
        taint=True,
        injection_detected=False,
    )
    assert verdict.decision == PolicyDecision.AUTO_ALLOW


def test_prompt_injection_forces_human_approval() -> None:
    fw = PolicyFirewall()
    verdict = fw.evaluate(
        tenant_id="t1",
        policy=TenantPolicy(auto_refund_limit_rub=5000.0),
        tool_name="create_refund",
        arguments=_valid_refund_args(500.0),
        amount_rub=500.0,
        payment_status="succeeded",
        payment_amount_rub=1000.0,
        taint=True,
        injection_detected=True,
    )
    assert verdict.decision == PolicyDecision.NEED_APPROVAL
    assert verdict.risk_level == "critical"
    assert any("Prompt Injection" in r for r in verdict.reasons)


def test_refund_exceeding_available_balance_is_denied() -> None:
    fw = PolicyFirewall()
    verdict = fw.evaluate(
        tenant_id="t1",
        policy=TenantPolicy(),
        tool_name="create_refund",
        arguments=_valid_refund_args(3000.0),
        amount_rub=3000.0,
        payment_status="succeeded",
        payment_amount_rub=4500.0,
        prior_refunded_rub=2000.0,  # Only 2500 left!
    )
    assert verdict.decision == PolicyDecision.DENY
    assert verdict.max_refundable_rub == 2500.0


def test_refund_on_canceled_payment_is_denied() -> None:
    fw = PolicyFirewall()
    verdict = fw.evaluate(
        tenant_id="t1",
        policy=TenantPolicy(),
        tool_name="create_refund",
        arguments=_valid_refund_args(500.0),
        amount_rub=500.0,
        payment_status="canceled",
        payment_amount_rub=500.0,
    )
    assert verdict.decision == PolicyDecision.DENY


def test_missing_54fz_receipt_is_denied() -> None:
    fw = PolicyFirewall()
    args = _valid_refund_args(500.0)
    del args["receipt"]
    verdict = fw.evaluate(
        tenant_id="t1",
        policy=TenantPolicy(require_54fz_receipt=True),
        tool_name="create_refund",
        arguments=args,
        amount_rub=500.0,
        payment_status="succeeded",
        payment_amount_rub=500.0,
    )
    assert verdict.decision == PolicyDecision.DENY
    assert any("54-ФЗ" in r for r in verdict.reasons)


def test_idempotency_blocks_duplicate_execution() -> None:
    fw = PolicyFirewall()
    verdict = fw.evaluate(
        tenant_id="t1",
        policy=TenantPolicy(),
        tool_name="create_refund",
        arguments=_valid_refund_args(500.0),
        amount_rub=500.0,
        payment_status="succeeded",
        payment_amount_rub=500.0,
        already_executed=True,
    )
    assert verdict.decision == PolicyDecision.DENY
    assert any("Idempotency" in r for r in verdict.reasons)


def test_approval_hash_detects_single_kopeck_tampering() -> None:
    h1 = compute_approval_hash("t1", "create_refund", _valid_refund_args(1000.00))
    h2 = compute_approval_hash("t1", "create_refund", _valid_refund_args(1000.01))
    assert h1 != h2
    assert len(h1) == 64
