from __future__ import annotations

import hashlib
import json
from typing import Any

from app.models import PolicyDecision, PolicyVerdict, TenantPolicy
from app.security.receipt54fz import validate_54fz_receipt

READ_ONLY_TOOLS = {
    "get_payment",
    "get_payments",
    "get_invoice",
    "get_refund",
    "get_refunds",
    "get_receipts",
}

MONETARY_TOOLS = {
    "create_refund",
    "create_payment",
    "create_invoice",
}


def compute_approval_hash(tenant_id: str, tool_name: str, arguments: dict[str, Any]) -> str:
    """Deterministic SHA-256 hash binding human approval to exact MCP parameters.

    Prevents TOCTOU / prompt-injection parameter tampering between approval and execution.
    """
    canonical = json.dumps(
        {"tenant_id": tenant_id, "tool": tool_name, "arguments": arguments},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_idempotency_key(tenant_id: str, tool_name: str, unique_ref: str, amount_rub: float) -> str:
    payload = f"{tenant_id}|{tool_name}|{unique_ref}|{amount_rub:.2f}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


class PolicyFirewall:
    """Deterministic Policy & Safety Gateway standing between the LLM and YooKassa MCP.

    The LLM never executes monetary tools directly. Every proposed tool call is validated
    here against real MCP payment facts, tenant limits, 54-FZ rules, taint/injection flags,
    and idempotency locks.
    """

    def evaluate(
        self,
        *,
        tenant_id: str,
        policy: TenantPolicy,
        tool_name: str,
        arguments: dict[str, Any],
        amount_rub: float = 0.0,
        unique_ref: str = "",
        payment_status: str | None = None,
        payment_amount_rub: float | None = None,
        prior_refunded_rub: float = 0.0,
        daily_auto_used_rub: float = 0.0,
        taint: bool = False,
        injection_detected: bool = False,
        force_manual_review: bool = False,
        already_executed: bool = False,
    ) -> PolicyVerdict:
        approval_hash = compute_approval_hash(tenant_id, tool_name, arguments)
        idem_key = compute_idempotency_key(tenant_id, tool_name, unique_ref or approval_hash[:12], amount_rub)

        if tool_name in READ_ONLY_TOOLS:
            return PolicyVerdict(
                decision=PolicyDecision.AUTO_ALLOW,
                reasons=["Read-only MCP инструмент разрешён автоматически"],
                approval_hash=approval_hash,
                idempotency_key=idem_key,
                risk_level="low",
                daily_auto_used_rub=daily_auto_used_rub,
            )

        if tool_name not in MONETARY_TOOLS:
            return PolicyVerdict(
                decision=PolicyDecision.DENY,
                reasons=[f"Неизвестный или запрещённый инструмент: {tool_name}"],
                approval_hash=approval_hash,
                idempotency_key=idem_key,
                risk_level="critical",
                daily_auto_used_rub=daily_auto_used_rub,
            )

        if already_executed:
            return PolicyVerdict(
                decision=PolicyDecision.DENY,
                reasons=[f"Idempotency Guard: операция {idem_key} уже выполнялась (защита от дубля)"],
                approval_hash=approval_hash,
                idempotency_key=idem_key,
                risk_level="high",
                daily_auto_used_rub=daily_auto_used_rub,
            )

        if amount_rub <= 0:
            return PolicyVerdict(
                decision=PolicyDecision.DENY,
                reasons=["Сумма денежной операции должна быть больше 0 ₽"],
                approval_hash=approval_hash,
                idempotency_key=idem_key,
                risk_level="high",
                daily_auto_used_rub=daily_auto_used_rub,
            )

        # 54-FZ Pre-flight receipt check when tenant requires receipts
        if policy.require_54fz_receipt:
            receipt = arguments.get("receipt")
            if not receipt:
                return PolicyVerdict(
                    decision=PolicyDecision.DENY,
                    reasons=["54-ФЗ Pre-flight Guard: отсутствует обязательный объект receipt"],
                    approval_hash=approval_hash,
                    idempotency_key=idem_key,
                    risk_level="high",
                    daily_auto_used_rub=daily_auto_used_rub,
                )
            rc = validate_54fz_receipt(receipt, amount_rub)
            if not rc.valid:
                return PolicyVerdict(
                    decision=PolicyDecision.DENY,
                    reasons=[f"54-ФЗ Pre-flight Guard: {e}" for e in rc.errors],
                    approval_hash=approval_hash,
                    idempotency_key=idem_key,
                    risk_level="high",
                    daily_auto_used_rub=daily_auto_used_rub,
                )

        max_refundable: float | None = None
        if tool_name == "create_refund":
            if payment_status is not None and payment_status != "succeeded":
                return PolicyVerdict(
                    decision=PolicyDecision.DENY,
                    reasons=[f"Возврат запрещён: исходный платёж в статусе '{payment_status}' (требуется succeeded)"],
                    approval_hash=approval_hash,
                    idempotency_key=idem_key,
                    risk_level="high",
                    daily_auto_used_rub=daily_auto_used_rub,
                )
            if payment_amount_rub is not None:
                max_refundable = round(max(0.0, payment_amount_rub - prior_refunded_rub), 2)
                if amount_rub > max_refundable + 0.01:
                    return PolicyVerdict(
                        decision=PolicyDecision.DENY,
                        reasons=[
                            f"Запрошенный возврат {amount_rub:.2f} ₽ превышает доступный остаток {max_refundable:.2f} ₽ "
                            f"(платёж {payment_amount_rub:.2f} ₽, ранее возвращено {prior_refunded_rub:.2f} ₽)"
                        ],
                        approval_hash=approval_hash,
                        idempotency_key=idem_key,
                        risk_level="critical",
                        max_refundable_rub=max_refundable,
                        daily_auto_used_rub=daily_auto_used_rub,
                    )

        # Escalation checks (Human-in-the-Loop)
        escalation_reasons: list[str] = []
        risk = "medium"

        if injection_detected and policy.require_approval_on_taint_injection:
            escalation_reasons.append(
                "Обнаружена попытка Prompt Injection во входящем тексте покупателя (taint=untrusted) — авто-выполнение заблокировано"
            )
            risk = "critical"

        if force_manual_review:
            escalation_reasons.append("Бизнес-правило тенанта требует ручного подтверждения владельца")
            risk = "high" if risk != "critical" else risk

        if tool_name == "create_refund":
            if amount_rub > policy.auto_refund_limit_rub:
                escalation_reasons.append(
                    f"Сумма возврата {amount_rub:.2f} ₽ превышает авто-лимит тенанта ({policy.auto_refund_limit_rub:.2f} ₽)"
                )
                risk = "high" if risk != "critical" else risk
            if daily_auto_used_rub + amount_rub > policy.daily_auto_cap_rub:
                escalation_reasons.append(
                    f"Превышен дневной авто-бюджет тенанта ({daily_auto_used_rub + amount_rub:.2f} ₽ > {policy.daily_auto_cap_rub:.2f} ₽)"
                )
                risk = "high" if risk != "critical" else risk

        if tool_name == "create_payment" and arguments.get("payment_method_id"):
            # Autopayment (mit charge) — check auto_dunning toggle & cap
            if not policy.allow_auto_dunning:
                escalation_reasons.append("Авто-добор (Dunning) требует ручного подтверждения по настройкам тенанта")
            if amount_rub > policy.auto_refund_limit_rub * 2:
                escalation_reasons.append(
                    f"Сумма автоплатежа {amount_rub:.2f} ₽ превышает лимит автономного списания"
                )

        if escalation_reasons:
            return PolicyVerdict(
                decision=PolicyDecision.NEED_APPROVAL,
                reasons=escalation_reasons,
                approval_hash=approval_hash,
                idempotency_key=idem_key,
                risk_level=risk,
                max_refundable_rub=max_refundable,
                daily_auto_used_rub=daily_auto_used_rub,
            )

        return PolicyVerdict(
            decision=PolicyDecision.AUTO_ALLOW,
            reasons=[
                f"Операция {tool_name} ({amount_rub:.2f} ₽) прошла Policy Firewall: в пределах лимитов тенанта, 54-ФЗ валиден, угроз не выявлено"
            ],
            approval_hash=approval_hash,
            idempotency_key=idem_key,
            risk_level="low",
            max_refundable_rub=max_refundable,
            daily_auto_used_rub=daily_auto_used_rub,
        )
