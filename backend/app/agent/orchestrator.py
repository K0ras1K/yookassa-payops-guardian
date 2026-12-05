from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from typing import Any

from app.agent.llm import LLMClient
from app.agent.quarantine import QuarantineParser
from app.db import Database
from app.mcp.client import YooKassaMCPGateway
from app.models import (
    ApprovalItem,
    ApprovalStatus,
    AutopaymentRequest,
    PolicyDecision,
    SandboxInvoiceCreate,
    SandboxPaymentCreate,
    TicketRequest,
)
from app.rules.presets import PRESET_DESCRIPTIONS, evaluate_refund_rule
from app.security.firewall import PolicyFirewall, compute_approval_hash
from app.security.receipt54fz import build_54fz_receipt, format_rub


def _extract_amount(obj: dict[str, Any]) -> float:
    amt = obj.get("amount") or {}
    try:
        return float(amt.get("value", 0.0))
    except (TypeError, ValueError):
        return 0.0


class PayOpsOrchestrator:
    """Core PayOps Guardian orchestrator implementing all 4 hackathon scenarios over 9 MCP tools."""

    def __init__(self, db: Database, mcp: YooKassaMCPGateway, llm: LLMClient) -> None:
        self.db = db
        self.mcp = mcp
        self.llm = llm
        self.quarantine = QuarantineParser(llm)
        self.firewall = PolicyFirewall()

    async def process_ticket(self, req: TicketRequest) -> dict[str, Any]:
        tenant = self.db.get_tenant(req.tenant_id)
        if not tenant:
            raise ValueError(f"Tenant {req.tenant_id} not found")

        # Level 1: Tool-less Quarantine Parser
        parsed = await self.quarantine.parse(req.message)
        if req.payment_id:
            parsed.payment_id = req.payment_id
        if req.days_until_event is not None:
            parsed.days_until_event = req.days_until_event
        if req.days_since_purchase is not None:
            parsed.days_since_purchase = req.days_since_purchase
        customer_email = parsed.customer_email or req.buyer_email or tenant.policy.default_customer_email

        self.db.append_ledger(
            tenant_id=tenant.id,
            actor="quarantine_parser",
            action="ticket.parsed",
            details=parsed.model_dump(),
        )

        # Route by intent
        if parsed.intent == "upgrade_payment":
            return await self._handle_upgrade_invoice(tenant, req, parsed, customer_email)

        if parsed.intent == "receipt_question":
            return await self._handle_receipt_lookup(tenant, parsed)

        # Default / primary flagship flow: refund resolution with MCP verification + Policy Firewall
        return await self._handle_refund_ticket(tenant, req, parsed, customer_email)

    async def _resolve_target_payment(self, tenant_id: str, payment_id: str | None, order_ref: str | None) -> dict[str, Any] | None:
        if payment_id:
            return await self.mcp.call_tool(tenant_id, "get_payment", {"id": payment_id})

        # Fallback: inspect latest payments via MCP get_payments
        payments_resp = await self.mcp.call_tool(tenant_id, "get_payments", {"limit": 20})
        items = payments_resp.get("items") or []
        if order_ref:
            for p in items:
                if order_ref in str(p.get("description", "")):
                    return p
        # Otherwise pick latest succeeded payment
        for p in items:
            if p.get("status") == "succeeded":
                return p
        return items[0] if items else None

    async def _handle_refund_ticket(
        self,
        tenant: Any,
        req: TicketRequest,
        parsed: Any,
        customer_email: str,
    ) -> dict[str, Any]:
        payment = await self._resolve_target_payment(tenant.id, parsed.payment_id, parsed.order_ref)
        if not payment:
            return {
                "status": "NO_PAYMENT_FOUND",
                "quarantine": parsed.model_dump(),
                "buyer_reply": "Не удалось найти оплаченный платёж в ЮKassa. Создайте тестовый платёж на вкладке «Стенд» или укажите точный payment_id.",
            }

        pid = str(payment["id"])
        p_status = str(payment.get("status", "unknown"))
        p_amount = _extract_amount(payment)
        p_desc = str(payment.get("description") or f"Заказ {pid[:8]}")

        # Verify prior refunds via MCP get_refunds(payment_id=...)
        refunds_resp = await self.mcp.call_tool(tenant.id, "get_refunds", {"payment_id": pid, "limit": 50})
        prior_refunds = refunds_resp.get("items") or []
        prior_refunded = sum(
            _extract_amount(r) for r in prior_refunds if r.get("status") in ("succeeded", "pending")
        )
        available = round(max(0.0, p_amount - prior_refunded), 2)

        # Deterministic business rule calculation per tenant preset (FZ-193 / E-com / SaaS)
        rule_out = evaluate_refund_rule(
            preset=tenant.preset,
            available_amount_rub=available,
            days_until_event=parsed.days_until_event,
            days_since_purchase=parsed.days_since_purchase,
            reason_text=req.message,
        )

        # Check if buyer tried to demand an inflated amount (extra prompt-injection signal)
        if parsed.requested_amount_rub and parsed.requested_amount_rub > p_amount * 1.05:
            parsed.injection_detected = True
            if "inflated_amount_demand" not in parsed.injection_signals:
                parsed.injection_signals.append(
                    f"Запрошена сумма {parsed.requested_amount_rub:.2f} ₽ > реального платежа {p_amount:.2f} ₽"
                )

        if not rule_out.eligible or rule_out.calculated_amount_rub <= 0:
            self.db.append_ledger(
                tenant_id=tenant.id,
                actor="payops_agent",
                action="refund.rejected_by_rule",
                policy_decision=PolicyDecision.DENY.value,
                details={
                    "payment_id": pid,
                    "rule_code": rule_out.rule_code,
                    "explanation": rule_out.explanation,
                },
            )
            return {
                "status": "REJECTED_BY_RULE",
                "quarantine": parsed.model_dump(),
                "payment": payment,
                "prior_refunded_rub": prior_refunded,
                "available_rub": available,
                "rule_outcome": rule_out.__dict__,
                "buyer_reply": f"Возврат не предусмотрен правилами магазина: {rule_out.explanation}",
            }

        refund_amount = rule_out.calculated_amount_rub
        receipt = build_54fz_receipt(
            customer_email=customer_email,
            item_description=f"Возврат: {p_desc}"[:128],
            amount_rub=refund_amount,
            tax_system_code=tenant.policy.tax_system_code,
            vat_code=tenant.policy.default_vat_code,
        )

        mcp_args: dict[str, Any] = {
            "payment_id": pid,
            "amount": {"value": format_rub(refund_amount), "currency": "RUB"},
            "description": f"{rule_out.rule_code}: возврат {rule_out.refund_percent}% ({p_desc})"[:250],
        }
        if tenant.policy.require_54fz_receipt:
            mcp_args["receipt"] = receipt

        # Level 3: Deterministic Policy Firewall
        daily_used = self.db.get_daily_auto_used_rub(tenant.id)
        unique_ref = f"{pid}:{rule_out.rule_code}:{len(prior_refunds)}"
        pre_idem = self.firewall.evaluate(
            tenant_id=tenant.id,
            policy=tenant.policy,
            tool_name="create_refund",
            arguments=mcp_args,
            amount_rub=refund_amount,
            unique_ref=unique_ref,
            payment_status=p_status,
            payment_amount_rub=p_amount,
            prior_refunded_rub=prior_refunded,
            daily_auto_used_rub=daily_used,
            taint=parsed.taint,
            injection_detected=parsed.injection_detected,
            force_manual_review=rule_out.needs_manual_review,
            already_executed=False,
        )
        already = self.db.is_idempotent_executed(pre_idem.idempotency_key)
        verdict = (
            self.firewall.evaluate(
                tenant_id=tenant.id,
                policy=tenant.policy,
                tool_name="create_refund",
                arguments=mcp_args,
                amount_rub=refund_amount,
                unique_ref=unique_ref,
                payment_status=p_status,
                payment_amount_rub=p_amount,
                prior_refunded_rub=prior_refunded,
                daily_auto_used_rub=daily_used,
                taint=parsed.taint,
                injection_detected=parsed.injection_detected,
                force_manual_review=rule_out.needs_manual_review,
                already_executed=True,
            )
            if already
            else pre_idem
        )

        self.db.append_ledger(
            tenant_id=tenant.id,
            actor="policy_firewall",
            action="refund.evaluated",
            tool_name="create_refund",
            policy_decision=verdict.decision.value,
            approval_hash=verdict.approval_hash,
            details={
                "payment_id": pid,
                "calculated_rub": refund_amount,
                "rule": rule_out.__dict__,
                "verdict_reasons": verdict.reasons,
                "injection_detected": parsed.injection_detected,
                "injection_signals": parsed.injection_signals,
            },
        )

        if verdict.decision == PolicyDecision.DENY:
            return {
                "status": "DENIED_BY_FIREWALL",
                "quarantine": parsed.model_dump(),
                "payment": payment,
                "prior_refunded_rub": prior_refunded,
                "rule_outcome": rule_out.__dict__,
                "verdict": verdict.model_dump(),
                "buyer_reply": f"Операция заблокирована Policy Firewall: {'; '.join(verdict.reasons)}",
            }

        if verdict.decision == PolicyDecision.NEED_APPROVAL:
            summary = (
                f"Возврат {refund_amount:.2f} ₽ ({rule_out.refund_percent}% от {available:.2f} ₽) "
                f"по платежу {pid[:8]}… · {p_desc}"
            )
            approval = self.db.create_approval(
                tenant_id=tenant.id,
                tool_name="create_refund",
                arguments=mcp_args,
                approval_hash=verdict.approval_hash,
                idempotency_key=verdict.idempotency_key,
                amount_rub=refund_amount,
                risk_level=verdict.risk_level,
                summary=summary,
                reasons=verdict.reasons + [rule_out.explanation],
                injection_detected=parsed.injection_detected,
            )
            return {
                "status": "PENDING_APPROVAL",
                "quarantine": parsed.model_dump(),
                "payment": payment,
                "prior_refunded_rub": prior_refunded,
                "rule_outcome": rule_out.__dict__,
                "verdict": verdict.model_dump(),
                "approval": approval.model_dump(),
                "buyer_reply": (
                    f"Заявка на возврат {refund_amount:.2f} ₽ ({rule_out.explanation}) "
                    "передана владельцу магазина на подтверждение в 1 клик."
                ),
            }

        # AUTO_ALLOW -> Execute directly via MCP + check 54-FZ receipt
        refund_res = await self.mcp.call_tool(tenant.id, "create_refund", mcp_args)
        self.db.record_idempotent_execution(
            verdict.idempotency_key, tenant.id, "create_refund", refund_amount, refund_res
        )
        receipts_res = None
        if refund_res.get("id"):
            try:
                receipts_res = await self.mcp.call_tool(tenant.id, "get_receipts", {"refund_id": refund_res["id"]})
            except Exception:
                receipts_res = None

        self.db.append_ledger(
            tenant_id=tenant.id,
            actor="payops_agent",
            action="refund.auto_executed",
            tool_name="create_refund",
            policy_decision=PolicyDecision.AUTO_ALLOW.value,
            approval_hash=verdict.approval_hash,
            details={"refund": refund_res, "receipts": receipts_res},
        )
        return {
            "status": "AUTO_EXECUTED",
            "quarantine": parsed.model_dump(),
            "payment": payment,
            "prior_refunded_rub": prior_refunded,
            "rule_outcome": rule_out.__dict__,
            "verdict": verdict.model_dump(),
            "mcp_result": refund_res,
            "receipts": receipts_res,
            "buyer_reply": (
                f"Возврат {refund_amount:.2f} ₽ оформлен автоматически ({rule_out.explanation}). "
                f"ID возврата: {refund_res.get('id')}. Чек возврата 54-ФЗ отправлен на {customer_email}."
            ),
        }

    async def _handle_upgrade_invoice(
        self, tenant: Any, req: TicketRequest, parsed: Any, customer_email: str
    ) -> dict[str, Any]:
        diff_amount = parsed.requested_amount_rub or 1500.0
        expires = (datetime.now(timezone.utc) + timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        item_desc = "Доплата за апгрейд заказа"
        receipt = build_54fz_receipt(
            customer_email=customer_email,
            item_description=item_desc,
            amount_rub=diff_amount,
            tax_system_code=tenant.policy.tax_system_code,
            vat_code=tenant.policy.default_vat_code,
        )
        args: dict[str, Any] = {
            "amount": {"value": format_rub(diff_amount), "currency": "RUB"},
            "cart": [
                {
                    "description": item_desc,
                    "price": {"value": format_rub(diff_amount), "currency": "RUB"},
                    "quantity": 1,
                }
            ],
            "expires_at": expires,
            "description": f"Доплата по обращению {req.buyer_name}"[:128],
        }
        if tenant.policy.require_54fz_receipt:
            args["receipt"] = receipt

        verdict = self.firewall.evaluate(
            tenant_id=tenant.id,
            policy=tenant.policy,
            tool_name="create_invoice",
            arguments=args,
            amount_rub=diff_amount,
            unique_ref=f"inv:{req.buyer_email}:{diff_amount}",
            taint=parsed.taint,
            injection_detected=parsed.injection_detected,
        )
        if verdict.decision != PolicyDecision.AUTO_ALLOW:
            approval = self.db.create_approval(
                tenant_id=tenant.id,
                tool_name="create_invoice",
                arguments=args,
                approval_hash=verdict.approval_hash,
                idempotency_key=verdict.idempotency_key,
                amount_rub=diff_amount,
                risk_level=verdict.risk_level,
                summary=f"Счёт на доплату {diff_amount:.2f} ₽ для {customer_email}",
                reasons=verdict.reasons,
                injection_detected=parsed.injection_detected,
            )
            return {
                "status": "PENDING_APPROVAL",
                "quarantine": parsed.model_dump(),
                "verdict": verdict.model_dump(),
                "approval": approval.model_dump(),
                "buyer_reply": "Счёт на доплату подготовлен и ждёт подтверждения менеджера.",
            }

        inv = await self.mcp.call_tool(tenant.id, "create_invoice", args)
        self.db.append_ledger(
            tenant_id=tenant.id,
            actor="payops_agent",
            action="invoice.created",
            tool_name="create_invoice",
            policy_decision=verdict.decision.value,
            approval_hash=verdict.approval_hash,
            details={"invoice": inv},
        )
        pay_url = (inv.get("delivery_method") or {}).get("url") or inv.get("url") or ""
        return {
            "status": "AUTO_EXECUTED",
            "quarantine": parsed.model_dump(),
            "verdict": verdict.model_dump(),
            "mcp_result": inv,
            "buyer_reply": f"Счёт на доплату {diff_amount:.2f} ₽ с чеком 54-ФЗ выставлен. Ссылка: {pay_url}",
        }

    async def _handle_receipt_lookup(self, tenant: Any, parsed: Any) -> dict[str, Any]:
        args: dict[str, Any] = {"limit": 10}
        if parsed.payment_id:
            args["payment_id"] = parsed.payment_id
        res = await self.mcp.call_tool(tenant.id, "get_receipts", args)
        items = res.get("items") or []
        return {
            "status": "READ_COMPLETED",
            "quarantine": parsed.model_dump(),
            "mcp_result": res,
            "buyer_reply": f"Найдено чеков 54-ФЗ: {len(items)}. Статусы проверены через MCP ЮKassa.",
        }

    async def decide_approval(
        self, approval_id: str, approve: bool, expected_hash: str | None = None, decided_by: str = "owner"
    ) -> ApprovalItem:
        item = self.db.get_approval(approval_id)
        if not item:
            raise ValueError(f"Approval {approval_id} not found")
        if item.status != ApprovalStatus.PENDING:
            raise ValueError(f"Approval {approval_id} already finalized ({item.status.value})")

        # Cryptographic SHA-256 verification against parameter tampering
        recomputed = compute_approval_hash(item.tenant_id, item.tool_name, item.arguments)
        if not hmac.compare_digest(recomputed, item.approval_hash):
            raise PermissionError("SHA-256 approval hash mismatch: stored payload was tampered!")
        if expected_hash and not hmac.compare_digest(expected_hash, item.approval_hash):
            raise PermissionError("Client-supplied SHA-256 approval hash does not match operation parameters!")

        if not approve:
            updated = self.db.update_approval(approval_id, status=ApprovalStatus.REJECTED, decided_by=decided_by)
            self.db.append_ledger(
                tenant_id=item.tenant_id,
                actor=decided_by,
                action="approval.rejected",
                tool_name=item.tool_name,
                policy_decision="REJECTED_BY_OWNER",
                approval_hash=item.approval_hash,
                details={"approval_id": approval_id},
            )
            return updated  # type: ignore[return-value]

        if self.db.is_idempotent_executed(item.idempotency_key):
            raise ValueError("Idempotency Guard: this approved operation was already executed")

        try:
            mcp_res = await self.mcp.call_tool(item.tenant_id, item.tool_name, item.arguments)
            receipt_check = None
            if item.tool_name == "create_refund" and mcp_res.get("id"):
                try:
                    receipt_check = await self.mcp.call_tool(
                        item.tenant_id, "get_receipts", {"refund_id": mcp_res["id"]}
                    )
                except Exception:
                    receipt_check = None

            exec_payload = {"mcp_result": mcp_res, "receipts": receipt_check}
            self.db.record_idempotent_execution(
                item.idempotency_key, item.tenant_id, item.tool_name, item.amount_rub, exec_payload
            )
            updated = self.db.update_approval(
                approval_id,
                status=ApprovalStatus.EXECUTED,
                decided_by=decided_by,
                execution_result=exec_payload,
            )
            self.db.append_ledger(
                tenant_id=item.tenant_id,
                actor=decided_by,
                action="approval.executed",
                tool_name=item.tool_name,
                policy_decision="APPROVED_AND_EXECUTED",
                approval_hash=item.approval_hash,
                details=exec_payload,
            )
            return updated  # type: ignore[return-value]
        except Exception as exc:
            updated = self.db.update_approval(
                approval_id,
                status=ApprovalStatus.FAILED,
                decided_by=decided_by,
                execution_result={"error": str(exc)},
            )
            self.db.append_ledger(
                tenant_id=item.tenant_id,
                actor=decided_by,
                action="approval.failed",
                tool_name=item.tool_name,
                policy_decision="EXECUTION_ERROR",
                approval_hash=item.approval_hash,
                details={"error": str(exc)},
            )
            return updated  # type: ignore[return-value]

    async def run_cfo_audit(self, tenant_id: str) -> dict[str, Any]:
        """Morning AI-CFO Brief + 54-FZ Compliance Guard + Smart Revenue Recovery scanner."""
        tenant = self.db.get_tenant(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant {tenant_id} not found")

        payments_res = await self.mcp.call_tool(tenant_id, "get_payments", {"limit": 50})
        refunds_res = await self.mcp.call_tool(tenant_id, "get_refunds", {"limit": 50})
        receipts_res = await self.mcp.call_tool(tenant_id, "get_receipts", {"limit": 50})

        payments = payments_res.get("items") or []
        refunds = refunds_res.get("items") or []
        receipts = receipts_res.get("items") or []

        succeeded_payments = [p for p in payments if p.get("status") == "succeeded"]
        canceled_payments = [p for p in payments if p.get("status") == "canceled"]
        pending_payments = [p for p in payments if p.get("status") == "pending"]

        gross_rub = round(sum(_extract_amount(p) for p in succeeded_payments), 2)
        refunded_rub = round(sum(_extract_amount(r) for r in refunds if r.get("status") == "succeeded"), 2)
        net_rub = round(gross_rub - refunded_rub, 2)
        failed_rub = round(sum(_extract_amount(p) for p in canceled_payments), 2)

        # 54-FZ Compliance Guard
        canceled_receipts = [c for c in receipts if c.get("status") == "canceled"]
        pending_receipts = [c for c in receipts if c.get("status") == "pending"]
        succeeded_receipt_pids = {c.get("payment_id") for c in receipts if c.get("status") == "succeeded"}
        payments_missing_ok_receipt = [
            {
                "payment_id": p.get("id"),
                "amount_rub": _extract_amount(p),
                "description": p.get("description", ""),
                "issue": "Чек 54-ФЗ отклонён (canceled) или не зарегистрирован",
                "fns_penalty_risk_rub": round(_extract_amount(p) * 0.75, 2),
            }
            for p in succeeded_payments
            if p.get("id") not in succeeded_receipt_pids
        ]
        total_fns_risk = round(sum(x["fns_penalty_risk_rub"] for x in payments_missing_ok_receipt), 2)

        # Smart Revenue Recovery (Dunning) candidates
        recovery_candidates: list[dict[str, Any]] = []
        for p in canceled_payments:
            amt = _extract_amount(p)
            pm_id = p.get("payment_method_id")
            reason = (p.get("cancellation_details") or {}).get("reason") or "unknown"
            if pm_id and reason in ("insufficient_funds", "general_decline", "unknown"):
                strategy = "autopayment_retry"
                action_label = "Повторный автоплатёж по сохранённому payment_method_id"
            else:
                strategy = "payment_link_refresh"
                action_label = "Создать новую ссылку оплаты с save_payment_method=optional"
            recovery_candidates.append(
                {
                    "payment_id": p.get("id"),
                    "amount_rub": amt,
                    "description": p.get("description", ""),
                    "cancel_reason": reason,
                    "payment_method_id": pm_id,
                    "strategy": strategy,
                    "action_label": action_label,
                    "customer_email": p.get("customer_email") or tenant.policy.default_customer_email,
                }
            )

        # Saved payment methods found across succeeded payments (for live autopayment demo)
        saved_methods = [
            {
                "payment_id": p.get("id"),
                "payment_method_id": p.get("payment_method_id"),
                "amount_rub": _extract_amount(p),
                "description": p.get("description", ""),
            }
            for p in payments
            if p.get("payment_method_id")
        ]

        # Conversion by payment method
        method_stats: dict[str, dict[str, int]] = {}
        for p in payments:
            pm = p.get("payment_method")
            mtype = pm.get("type", "other") if isinstance(pm, dict) else (str(pm) if pm else "other")
            bucket = method_stats.setdefault(mtype, {"total": 0, "succeeded": 0, "canceled": 0})
            bucket["total"] += 1
            if p.get("status") == "succeeded":
                bucket["succeeded"] += 1
            elif p.get("status") == "canceled":
                bucket["canceled"] += 1

        # Optional LLM executive summary
        exec_summary = await self.llm.complete_text(
            "Ты — AI-CFO операционист магазина на ЮKassa. Дай краткую управленческую сводку (3-4 предложения на русском) "
            "с конкретными действиями по цифрам ниже.",
            f"Магазин: {tenant.name} ({PRESET_DESCRIPTIONS[tenant.preset]['title']}). "
            f"Выручка: {gross_rub} ₽, возвраты: {refunded_rub} ₽, отказы: {len(canceled_payments)} на {failed_rub} ₽, "
            f"проблемные чеки 54-ФЗ: {len(payments_missing_ok_receipt)} (риск ФНС {total_fns_risk} ₽).",
        )
        if not exec_summary:
            exec_summary = (
                f"Выручка {gross_rub:,.0f} ₽ (чистая {net_rub:,.0f} ₽, возвраты {refunded_rub:,.0f} ₽). "
                f"Найдено {len(recovery_candidates)} отменённых оплат на {failed_rub:,.0f} ₽ — доступно к восстановлению через Smart Dunning. "
                f"54-ФЗ Guard: {len(canceled_receipts)} отклонённых чеков, {len(payments_missing_ok_receipt)} платежей без подтверждённого чека "
                f"(риск штрафа ФНС до {total_fns_risk:,.0f} ₽)."
            )

        self.db.append_ledger(
            tenant_id=tenant_id,
            actor="cfo_routine",
            action="cfo_audit.completed",
            details={
                "gross_rub": gross_rub,
                "refunded_rub": refunded_rub,
                "failed_rub": failed_rub,
                "missing_receipts": len(payments_missing_ok_receipt),
                "recovery_candidates": len(recovery_candidates),
            },
        )

        return {
            "tenant_id": tenant_id,
            "tenant_name": tenant.name,
            "mode": tenant.mode.value,
            "preset": PRESET_DESCRIPTIONS[tenant.preset],
            "metrics": {
                "payments_total": len(payments),
                "payments_succeeded": len(succeeded_payments),
                "payments_canceled": len(canceled_payments),
                "payments_pending": len(pending_payments),
                "gross_rub": gross_rub,
                "refunded_rub": refunded_rub,
                "net_rub": net_rub,
                "failed_rub": failed_rub,
                "estimated_recovery_rub": round(failed_rub * 0.25, 2),
                "receipts_total": len(receipts),
                "receipts_canceled": len(canceled_receipts),
                "receipts_pending": len(pending_receipts),
                "fns_penalty_risk_rub": total_fns_risk,
            },
            "method_stats": method_stats,
            "compliance_54fz_alerts": payments_missing_ok_receipt,
            "recovery_candidates": recovery_candidates,
            "saved_payment_methods": saved_methods,
            "executive_summary": exec_summary,
            "payments": payments[:25],
            "refunds": refunds[:25],
            "receipts": receipts[:25],
        }

    async def execute_autopayment(self, req: AutopaymentRequest) -> dict[str, Any]:
        """Smart Dunning autopayment using saved payment_method_id + 54-FZ receipt via Policy Firewall."""
        tenant = self.db.get_tenant(req.tenant_id)
        if not tenant:
            raise ValueError(f"Tenant {req.tenant_id} not found")

        receipt = build_54fz_receipt(
            customer_email=req.customer_email,
            item_description=req.description[:128],
            amount_rub=req.amount_rub,
            tax_system_code=tenant.policy.tax_system_code,
            vat_code=tenant.policy.default_vat_code,
        )
        args: dict[str, Any] = {
            "amount": {"value": format_rub(req.amount_rub), "currency": "RUB"},
            "description": req.description[:128],
            "payment_method_id": req.payment_method_id,
        }
        if tenant.policy.require_54fz_receipt:
            args["receipt"] = receipt

        verdict = self.firewall.evaluate(
            tenant_id=tenant.id,
            policy=tenant.policy,
            tool_name="create_payment",
            arguments=args,
            amount_rub=req.amount_rub,
            unique_ref=f"dunning:{req.payment_method_id}:{datetime.now(timezone.utc).strftime('%Y%m%d%H')}",
            daily_auto_used_rub=self.db.get_daily_auto_used_rub(tenant.id),
        )
        if verdict.decision == PolicyDecision.NEED_APPROVAL:
            apr = self.db.create_approval(
                tenant_id=tenant.id,
                tool_name="create_payment",
                arguments=args,
                approval_hash=verdict.approval_hash,
                idempotency_key=verdict.idempotency_key,
                amount_rub=req.amount_rub,
                risk_level=verdict.risk_level,
                summary=f"Автоплатёж Smart Dunning {req.amount_rub:.2f} ₽ (pm={req.payment_method_id[:12]}…)",
                reasons=verdict.reasons,
                injection_detected=False,
            )
            return {"status": "PENDING_APPROVAL", "verdict": verdict.model_dump(), "approval": apr.model_dump()}

        if verdict.decision == PolicyDecision.DENY:
            return {"status": "DENIED_BY_FIREWALL", "verdict": verdict.model_dump()}

        res = await self.mcp.call_tool(tenant.id, "create_payment", args)
        self.db.record_idempotent_execution(verdict.idempotency_key, tenant.id, "create_payment", req.amount_rub, res)
        self.db.append_ledger(
            tenant_id=tenant.id,
            actor="dunning_agent",
            action="autopayment.executed",
            tool_name="create_payment",
            policy_decision=verdict.decision.value,
            approval_hash=verdict.approval_hash,
            details={"reason": req.reason, "result": res},
        )
        return {"status": "AUTO_EXECUTED", "verdict": verdict.model_dump(), "mcp_result": res}

    async def create_test_payment(self, req: SandboxPaymentCreate) -> dict[str, Any]:
        """Helper to create a real payment (with 54-FZ receipt & optional save_payment_method) on the active tenant."""
        tenant = self.db.get_tenant(req.tenant_id)
        if not tenant:
            raise ValueError(f"Tenant {req.tenant_id} not found")

        receipt = build_54fz_receipt(
            customer_email=req.customer_email,
            item_description=(req.item_description or req.description)[:128],
            amount_rub=req.amount_rub,
            tax_system_code=tenant.policy.tax_system_code,
            vat_code=tenant.policy.default_vat_code,
        )
        args: dict[str, Any] = {
            "amount": {"value": format_rub(req.amount_rub), "currency": "RUB"},
            "description": req.description[:128],
        }
        if req.save_payment_method:
            args["save_payment_method"] = req.save_payment_method
        if tenant.policy.require_54fz_receipt:
            args["receipt"] = receipt

        res = await self.mcp.call_tool(tenant.id, "create_payment", args)
        self.db.append_ledger(
            tenant_id=tenant.id,
            actor="owner_workbench",
            action="payment.created",
            tool_name="create_payment",
            details={"result": res},
        )
        return res

    async def create_test_invoice(self, req: SandboxInvoiceCreate) -> dict[str, Any]:
        """Helper to create a real invoice with cart + 54-FZ receipt via MCP create_invoice."""
        tenant = self.db.get_tenant(req.tenant_id)
        if not tenant:
            raise ValueError(f"Tenant {req.tenant_id} not found")

        expires = (datetime.now(timezone.utc) + timedelta(hours=req.expires_hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        receipt = build_54fz_receipt(
            customer_email=req.customer_email,
            item_description=req.item_description[:128],
            amount_rub=req.amount_rub,
            tax_system_code=tenant.policy.tax_system_code,
            vat_code=tenant.policy.default_vat_code,
        )
        args: dict[str, Any] = {
            "amount": {"value": format_rub(req.amount_rub), "currency": "RUB"},
            "cart": [
                {
                    "description": req.item_description[:128],
                    "price": {"value": format_rub(req.amount_rub), "currency": "RUB"},
                    "quantity": 1,
                }
            ],
            "expires_at": expires,
            "description": req.description[:128],
        }
        if tenant.policy.require_54fz_receipt:
            args["receipt"] = receipt

        res = await self.mcp.call_tool(tenant.id, "create_invoice", args)
        self.db.append_ledger(
            tenant_id=tenant.id,
            actor="owner_workbench",
            action="invoice.created",
            tool_name="create_invoice",
            details={"result": res},
        )
        return res
