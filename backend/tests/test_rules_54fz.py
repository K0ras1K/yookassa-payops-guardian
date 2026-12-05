from app.models import RulePresetId
from app.rules.presets import evaluate_refund_rule
from app.security.receipt54fz import build_54fz_receipt, validate_54fz_receipt


def test_fz193_tiers() -> None:
    r10 = evaluate_refund_rule(preset=RulePresetId.EVENTS_FZ193, available_amount_rub=4000.0, days_until_event=12)
    assert r10.eligible and r10.refund_percent == 100 and r10.calculated_amount_rub == 4000.0

    r6 = evaluate_refund_rule(preset=RulePresetId.EVENTS_FZ193, available_amount_rub=4500.0, days_until_event=6)
    assert r6.eligible and r6.refund_percent == 50 and r6.calculated_amount_rub == 2250.0

    r3 = evaluate_refund_rule(preset=RulePresetId.EVENTS_FZ193, available_amount_rub=3000.0, days_until_event=4)
    assert r3.eligible and r3.refund_percent == 30 and r3.calculated_amount_rub == 900.0

    r1 = evaluate_refund_rule(preset=RulePresetId.EVENTS_FZ193, available_amount_rub=3000.0, days_until_event=1)
    assert not r1.eligible and r1.calculated_amount_rub == 0.0

    rm = evaluate_refund_rule(
        preset=RulePresetId.EVENTS_FZ193, available_amount_rub=3000.0, days_until_event=1, reason_text="Есть справка из больницы"
    )
    assert rm.eligible and rm.needs_manual_review and rm.refund_percent == 100


def test_ecommerce_and_saas_presets() -> None:
    ec = evaluate_refund_rule(preset=RulePresetId.ECOMMERCE_14D, available_amount_rub=2000.0, days_since_purchase=10)
    assert ec.eligible and ec.refund_percent == 100 and not ec.needs_manual_review

    ec_late = evaluate_refund_rule(preset=RulePresetId.ECOMMERCE_14D, available_amount_rub=2000.0, days_since_purchase=21)
    assert ec_late.needs_manual_review

    saas = evaluate_refund_rule(preset=RulePresetId.SAAS_DUNNING, available_amount_rub=1990.0, days_since_purchase=8)
    assert saas.eligible and saas.refund_percent == 50 and saas.calculated_amount_rub == 995.0


def test_54fz_receipt_validator_catches_mismatch_and_missing_fields() -> None:
    good = build_54fz_receipt(customer_email="a@b.ru", item_description="Услуга", amount_rub=2500.0)
    assert validate_54fz_receipt(good, 2500.0).valid

    bad_sum = validate_54fz_receipt(good, 2600.0)
    assert not bad_sum.valid
    assert any("не совпадает" in e for e in bad_sum.errors)

    bad_customer = dict(good, customer={})
    assert not validate_54fz_receipt(bad_customer, 2500.0).valid
