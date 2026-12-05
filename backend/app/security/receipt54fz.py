from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any


VALID_PAYMENT_SUBJECTS = {
    "commodity",
    "excise",
    "job",
    "service",
    "gambling_bet",
    "gambling_prize",
    "lottery",
    "lottery_prize",
    "intellectual_activity",
    "payment",
    "agent_commission",
    "composite",
    "another",
}

VALID_PAYMENT_MODES = {
    "full_prepayment",
    "partial_prepayment",
    "advance",
    "full_payment",
    "partial_payment",
    "credit",
    "credit_payment",
}


@dataclass(frozen=True)
class ReceiptValidationResult:
    valid: bool
    errors: list[str]
    total_rub: float


def format_rub(amount: float | Decimal) -> str:
    d = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{d:.2f}"


def build_54fz_receipt(
    *,
    customer_email: str,
    item_description: str,
    amount_rub: float,
    quantity: int = 1,
    tax_system_code: int = 2,
    vat_code: int = 1,
    payment_subject: str = "service",
    payment_mode: str = "full_payment",
) -> dict[str, Any]:
    """Build a compliant 54-FZ receipt object accepted by YooKassa Hackathon MCP."""
    unit_price = Decimal(str(amount_rub)) / Decimal(str(quantity))
    return {
        "customer": {"email": customer_email},
        "internet": True,
        "tax_system_code": tax_system_code,
        "items": [
            {
                "description": item_description[:128],
                "amount": {"value": format_rub(unit_price), "currency": "RUB"},
                "quantity": quantity,
                "measure": "piece",
                "vat_code": vat_code,
                "payment_subject": payment_subject,
                "payment_mode": payment_mode,
            }
        ],
    }


def validate_54fz_receipt(receipt: dict[str, Any], expected_amount_rub: float) -> ReceiptValidationResult:
    """Pre-flight validator ensuring 54-FZ receipt compliance before calling MCP."""
    errors: list[str] = []

    customer = receipt.get("customer") or {}
    if not customer.get("email") and not customer.get("phone"):
        errors.append("receipt.customer требует email или phone (54-ФЗ)")

    if receipt.get("internet") is not True:
        errors.append("receipt.internet должен быть true для интернет-платежа (тег 1125)")

    tax = receipt.get("tax_system_code")
    if not isinstance(tax, int) or not (1 <= tax <= 6):
        errors.append("receipt.tax_system_code должен быть целым от 1 до 6 (тег 1055)")

    items = receipt.get("items") or []
    if not items or len(items) > 100:
        errors.append("receipt.items должен содержать от 1 до 100 позиций")

    total = Decimal("0.00")
    for idx, item in enumerate(items):
        desc = str(item.get("description", "")).strip()
        if not (1 <= len(desc) <= 128):
            errors.append(f"items[{idx}].description: длина от 1 до 128 символов (тег 1030)")

        amt = item.get("amount") or {}
        try:
            val = Decimal(str(amt.get("value", "")))
            if val <= 0:
                errors.append(f"items[{idx}].amount.value должно быть > 0")
        except Exception:
            val = Decimal("0")
            errors.append(f"items[{idx}].amount.value невалидный формат суммы")

        if amt.get("currency") != "RUB":
            errors.append(f"items[{idx}].amount.currency ожидается RUB")

        qty = item.get("quantity")
        if not isinstance(qty, (int, float)) or qty <= 0:
            errors.append(f"items[{idx}].quantity должно быть > 0 (тег 1023)")
            qty = 0

        total += val * Decimal(str(qty))

        if item.get("measure") != "piece":
            errors.append(f"items[{idx}].measure для хакатон-MCP должно быть 'piece' (тег 2108)")

        vat = item.get("vat_code")
        if not isinstance(vat, int) or not (1 <= vat <= 12):
            errors.append(f"items[{idx}].vat_code должен быть от 1 до 12 (тег 1199)")

        if item.get("payment_subject") not in VALID_PAYMENT_SUBJECTS:
            errors.append(f"items[{idx}].payment_subject невалиден (тег 1212)")

        if item.get("payment_mode") not in VALID_PAYMENT_MODES:
            errors.append(f"items[{idx}].payment_mode невалиден (тег 1214)")

    expected = Decimal(str(expected_amount_rub)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_q = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if items and abs(total_q - expected) > Decimal("0.01"):
        errors.append(
            f"Сумма позиций чека ({total_q} ₽) не совпадает с суммой операции ({expected} ₽)"
        )

    return ReceiptValidationResult(valid=len(errors) == 0, errors=errors, total_rub=float(total_q))
