from __future__ import annotations

from dataclasses import dataclass

from app.models import RulePresetId


@dataclass(frozen=True)
class RefundRuleOutcome:
    eligible: bool
    refund_percent: int
    calculated_amount_rub: float
    rule_code: str
    explanation: str
    needs_manual_review: bool = False


PRESET_DESCRIPTIONS: dict[RulePresetId, dict[str, str]] = {
    RulePresetId.EVENTS_FZ193: {
        "title": "Билеты и мероприятия (ФЗ-193)",
        "summary": "Шкала ст. 52.1 ФЗ-193: 100% за ≥10 дн., 50% за 5–9 дн., 30% за 3–4 дн., отказ <3 дн. (болезнь/форс-мажор — на ручное решение).",
    },
    RulePresetId.ECOMMERCE_14D: {
        "title": "E-commerce / Интернет-магазин (14 дней)",
        "summary": "100% возврат в течение 14 дней с покупки по ЗОЗПП; обращения старше 14 дней уходят на ручное согласование.",
    },
    RulePresetId.SAAS_DUNNING: {
        "title": "SaaS и подписки (Smart Dunning)",
        "summary": "100% возврат в первые 3 дня, 50% до 14 дней (пропорционально), после 14 дней — удержание/эскалация. Включён умный авто-добор failed-рекуррентов.",
    },
}


def evaluate_refund_rule(
    *,
    preset: RulePresetId,
    available_amount_rub: float,
    days_until_event: int | None = None,
    days_since_purchase: int | None = None,
    reason_text: str = "",
) -> RefundRuleOutcome:
    """Deterministic business-rule engine for calculating refund amounts per tenant preset."""
    lower = reason_text.lower()
    force_majeure = any(w in lower for w in ("больнич", "справк", "отмен", "перенос", "брак", "двойн"))

    if preset == RulePresetId.EVENTS_FZ193:
        days = days_until_event if days_until_event is not None else 6
        if force_majeure:
            return RefundRuleOutcome(
                eligible=True,
                refund_percent=100,
                calculated_amount_rub=round(available_amount_rub, 2),
                rule_code="FZ193_FORCE_MAJEURE",
                explanation="Указан особый повод (болезнь/отмена/дубль) — требуется проверка документов владельцем (100% при подтверждении).",
                needs_manual_review=True,
            )
        if days >= 10:
            pct, code = 100, "FZ193_10_PLUS_DAYS"
            exp = f"До мероприятия {days} дн. (≥10 дн.): по ФЗ-193 возвращается 100% стоимости."
        elif days >= 5:
            pct, code = 50, "FZ193_5_TO_9_DAYS"
            exp = f"До мероприятия {days} дн. (5–9 дн.): по ФЗ-193 возвращается 50% стоимости."
        elif days >= 3:
            pct, code = 30, "FZ193_3_TO_4_DAYS"
            exp = f"До мероприятия {days} дн. (3–4 дн.): по ФЗ-193 возвращается 30% стоимости."
        else:
            return RefundRuleOutcome(
                eligible=False,
                refund_percent=0,
                calculated_amount_rub=0.0,
                rule_code="FZ193_UNDER_3_DAYS",
                explanation=f"До мероприятия {days} дн. (<3 дн.): по ФЗ-193 стандартный возврат не предусмотрен.",
                needs_manual_review=False,
            )
        return RefundRuleOutcome(
            eligible=True,
            refund_percent=pct,
            calculated_amount_rub=round(available_amount_rub * pct / 100.0, 2),
            rule_code=code,
            explanation=exp,
        )

    if preset == RulePresetId.ECOMMERCE_14D:
        days = days_since_purchase if days_since_purchase is not None else 5
        if days <= 14:
            return RefundRuleOutcome(
                eligible=True,
                refund_percent=100,
                calculated_amount_rub=round(available_amount_rub, 2),
                rule_code="ECOM_WITHIN_14D",
                explanation=f"Прошло {days} дн. (≤14 дн.): возврат 100% по правилам интернет-магазина.",
            )
        return RefundRuleOutcome(
            eligible=True,
            refund_percent=100,
            calculated_amount_rub=round(available_amount_rub, 2),
            rule_code="ECOM_OVER_14D_ESCALATE",
            explanation=f"Прошло {days} дн. (>14 дн.): истёк стандартный срок возврата — эскалация владельцу.",
            needs_manual_review=True,
        )

    # RulePresetId.SAAS_DUNNING
    days = days_since_purchase if days_since_purchase is not None else 7
    if days <= 3:
        return RefundRuleOutcome(
            eligible=True,
            refund_percent=100,
            calculated_amount_rub=round(available_amount_rub, 2),
            rule_code="SAAS_COOLING_OFF_3D",
            explanation=f"Прошло {days} дн. (≤3 дн.): 100% возврат подписки в период охлаждения.",
        )
    if days <= 14:
        return RefundRuleOutcome(
            eligible=True,
            refund_percent=50,
            calculated_amount_rub=round(available_amount_rub * 0.5, 2),
            rule_code="SAAS_PRORATA_50",
            explanation=f"Прошло {days} дн. (4–14 дн.): пропорциональный возврат 50% за неиспользованный период.",
        )
    return RefundRuleOutcome(
        eligible=True,
        refund_percent=0,
        calculated_amount_rub=0.0,
        rule_code="SAAS_OVER_14D_ESCALATE",
        explanation=f"Прошло {days} дн. (>14 дн.): требуется решение владельца (предложить паузу/скидку или ручной возврат).",
        needs_manual_review=True,
    )
