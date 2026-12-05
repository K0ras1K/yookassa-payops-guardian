from __future__ import annotations

import logging
from typing import Any

import httpx

from app.agent.orchestrator import PayOpsOrchestrator
from app.config import settings
from app.db import Database
from app.models import (
    AutopaymentRequest,
    ChannelInboundRequest,
    TelegramActionRequest,
    TelegramConfigRequest,
    TicketRequest,
)

logger = logging.getLogger("payops.channels")


def _fmt_rub(val: float | int | None) -> str:
    n = round(float(val or 0))
    return f"{n:,}".replace(",", " ") + " ₽"


async def send_telegram_bot_message(
    bot_token: str,
    chat_id: str,
    text: str,
    buttons: list[list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """Send a real Telegram Bot API message with optional inline keyboard buttons."""
    if not bot_token or not chat_id:
        return {"sent": False, "reason": "not_configured"}
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
    }
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload)
            data = resp.json()
            return {"sent": bool(data.get("ok")), "telegram_response": data}
    except Exception as exc:
        logger.warning("Telegram sendMessage failed: %s", exc)
        return {"sent": False, "error": str(exc)}


async def probe_yookassa_mcp(mcp_url: str, mcp_token: str) -> dict[str, Any]:
    """Live JSON-RPC probe of a YooKassa MCP token during 60-second onboarding.

    Never persists or logs the raw token.
    """
    payload = {
        "jsonrpc": "2.0",
        "id": "probe-1",
        "method": "tools/list",
        "params": {},
    }
    headers = {
        "Authorization": f"Bearer {mcp_token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(mcp_url, json=payload, headers=headers)
        if resp.status_code != 200:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "error": f"ЮKassa вернула HTTP {resp.status_code}. Проверьте ключ.",
                "tools": [],
                "count": 0,
            }
        data = resp.json()
        if "error" in data:
            return {
                "ok": False,
                "error": str(data["error"]),
                "tools": [],
                "count": 0,
            }
        tools = data.get("result", {}).get("tools", [])
        names = [t.get("name", "") for t in tools if isinstance(t, dict)]
        return {
            "ok": True,
            "count": len(names),
            "tools": names,
        }


class ChannelEngine:
    """Connects real buyer Email/Chat inbound events, PayOps Agent trace, and Owner Telegram 1-click actions."""

    def __init__(self, db: Database, orchestrator: PayOpsOrchestrator) -> None:
        self.db = db
        self.orchestrator = orchestrator

    async def process_inbound(self, req: ChannelInboundRequest) -> dict[str, Any]:
        tenant = self.db.get_tenant(req.tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found: {req.tenant_id}")

        support_email = tenant.policy.support_email or "support@shop.ru"
        inbound_msg = self.db.append_channel_message(
            tenant_id=req.tenant_id,
            channel="email",
            direction="inbound",
            sender=f"{req.sender_name} <{req.sender_email}>",
            subject=req.subject,
            body=req.body,
            action_kind="info",
            action_state="info",
            metadata={"channel_source": req.channel, "payment_id": req.payment_id},
        )

        ticket_res = await self.orchestrator.process_ticket(
            TicketRequest(
                tenant_id=req.tenant_id,
                channel=req.channel,
                buyer_name=req.sender_name,
                buyer_email=req.sender_email,
                message=req.body,
                payment_id=req.payment_id,
                days_until_event=req.days_until_event,
                days_since_purchase=req.days_since_purchase,
            )
        )

        quarantine = ticket_res.get("quarantine") or {}
        injection = bool(quarantine.get("injection_detected"))
        approval = ticket_res.get("approval")
        verdict = ticket_res.get("policy_verdict") or {}
        decision = verdict.get("decision") or ticket_res.get("status") or "DONE"
        buyer_reply = (
            ticket_res.get("buyer_reply")
            or ticket_res.get("message")
            or "Обращение получено и обработано Операционистом ЮKassa."
        )
        invoice_url = (ticket_res.get("invoice") or {}).get("url") or (
            ticket_res.get("mcp_result") or {}
        ).get("url")

        # Build clean step-by-step live trace for the UI
        steps: list[dict[str, Any]] = [
            {
                "title": "Проверка письма",
                "status": "warn" if injection else "ok",
                "detail": (
                    "В письме найдена попытка навязать сумму — команда отброшена, письмо изолировано"
                    if injection
                    else "Письмо разобрано безопасно, без прямого доступа к деньгам"
                ),
            },
            {
                "title": "Сверка с ЮKassa",
                "status": "ok",
                "detail": (
                    f"Выставлен счёт с чеком 54-ФЗ ({invoice_url})"
                    if invoice_url
                    else f"Платёж и статус проверены в ЮKassa"
                ),
            },
        ]

        if approval:
            amount_rub = float(approval.get("amount_rub") or 0)
            steps.append(
                {
                    "title": "Policy Firewall + чек 54-ФЗ",
                    "status": "ok",
                    "detail": f"К возврату {_fmt_rub(amount_rub)} · чек 54-ФЗ проверен · подпись SHA-256 {str(approval.get('approval_hash', ''))[:12]}…",
                }
            )
            steps.append(
                {
                    "title": "Пуш владельцу в Telegram",
                    "status": "pending",
                    "detail": "Отправлена 1-клик карточка в Telegram владельца; покупателю ушла отбивка на почту",
                }
            )
        elif decision == "AUTO_ALLOW" or ticket_res.get("status") in ("AUTO_EXECUTED", "INVOICE_CREATED"):
            steps.append(
                {
                    "title": "Автопилот + ответ покупателю",
                    "status": "ok",
                    "detail": "Выполнено автоматически в ЮKassa с чеком 54-ФЗ, ответ отправлен покупателю",
                }
            )
        else:
            steps.append(
                {
                    "title": "Policy Firewall · отказ / ответ",
                    "status": "warn",
                    "detail": "; ".join(verdict.get("reasons") or [str(ticket_res.get("status", "Отклонено"))]),
                }
            )

        trace_msg = self.db.append_channel_message(
            tenant_id=req.tenant_id,
            channel="agent_trace",
            direction="system",
            sender="PayOps Guardian",
            subject=f"Трасса: {req.subject}",
            body=steps[-1]["detail"],
            approval_id=approval.get("id") if approval else None,
            approval_hash=approval.get("approval_hash") if approval else None,
            amount_rub=float(approval.get("amount_rub")) if approval else None,
            action_kind="approval" if approval else "info",
            action_state="pending" if approval else "executed",
            metadata={"steps": steps, "injection_detected": injection},
        )

        # Outbound Email to buyer
        if approval:
            email_out_body = (
                f"{req.sender_name}, ваше обращение принято. Мы сверили заказ в ЮKassa и "
                f"рассчитали возврат {_fmt_rub(approval.get('amount_rub'))} по правилам магазина. "
                f"Подтвердим операцию в течение пары минут и сразу пришлём чек возврата 54-ФЗ."
            )
        else:
            email_out_body = buyer_reply
            if invoice_url and invoice_url not in email_out_body:
                email_out_body += f"\n\nСсылка на оплату ЮKassa (с чеком 54-ФЗ): {invoice_url}"

        email_out = self.db.append_channel_message(
            tenant_id=req.tenant_id,
            channel="email",
            direction="outbound",
            sender=f"Операционист ЮKassa <{support_email}>",
            subject=f"Re: {req.subject}",
            body=email_out_body,
            approval_id=approval.get("id") if approval else None,
            amount_rub=float(approval.get("amount_rub")) if approval else None,
            action_kind="info",
            action_state="pending" if approval else "executed",
            metadata={"invoice_url": invoice_url, "to": req.sender_email},
        )

        # Telegram Owner Push (both in DB stream & real Telegram Bot API if configured)
        tg_sent_live: dict[str, Any] = {"sent": False, "reason": "demo_mode"}
        bot_token = self.db.get_tenant_telegram_token(req.tenant_id) or settings.telegram_bot_token.strip()
        chat_id = tenant.policy.telegram_chat_id
        subscriber_ids = [s["chat_id"] for s in self.db.list_telegram_subscribers()] if settings.telegram_bot_token.strip() else []
        target_chat_ids = list(dict.fromkeys(([chat_id] if chat_id else []) + subscriber_ids))

        if approval:
            amt = float(approval.get("amount_rub") or 0)
            tg_text = (
                f"{'🛡 Инъекция перехвачена · ' if injection else ''}Нужен 1 клик ({tenant.name})\n\n"
                f"От: {req.sender_name} ({req.sender_email})\n"
                f"К возврату по правилам: {_fmt_rub(amt)} (чек 54-ФЗ готов)\n"
                f"SHA-256: {str(approval.get('approval_hash', ''))[:14]}…"
            )
            tg_msg = self.db.append_channel_message(
                tenant_id=req.tenant_id,
                channel="telegram_owner",
                direction="outbound",
                sender=settings.telegram_bot_username or tenant.policy.telegram_bot_username or "@PayOpsGuardianBot",
                subject=f"Нужен 1 клик · {_fmt_rub(amt)}",
                body=tg_text,
                approval_id=approval["id"],
                approval_hash=approval["approval_hash"],
                amount_rub=amt,
                action_kind="approval",
                action_state="pending",
                metadata={
                    "injection_detected": injection,
                    "buyer_email": req.sender_email,
                    "buyer_name": req.sender_name,
                    "subject": req.subject,
                },
            )
            if bot_token and target_chat_ids and req.channel != "telegram_buyer":
                btns = [
                    [
                        {
                            "text": f"✅ Вернуть {_fmt_rub(amt)}",
                            "callback_data": f"ok:{approval['id']}",
                        },
                        {
                            "text": "❌ Отклонить",
                            "callback_data": f"no:{approval['id']}",
                        },
                    ]
                ]
                sent_count = 0
                for cid in target_chat_ids:
                    r = await send_telegram_bot_message(bot_token, cid, tg_text, buttons=btns)
                    if r.get("sent"):
                        sent_count += 1
                tg_sent_live = {"sent": sent_count > 0, "recipients": sent_count}
        else:
            tg_text = (
                f"✅ Агент отработал сам ({tenant.name})\n"
                f"Письмо от {req.sender_name}: {buyer_reply}"
            )
            tg_msg = self.db.append_channel_message(
                tenant_id=req.tenant_id,
                channel="telegram_owner",
                direction="outbound",
                sender=settings.telegram_bot_username or tenant.policy.telegram_bot_username or "@PayOpsGuardianBot",
                subject="Выполнено на автопилоте",
                body=tg_text,
                action_kind="info",
                action_state="executed",
                metadata={"invoice_url": invoice_url},
            )
            if bot_token and target_chat_ids and req.channel != "telegram_buyer":
                sent_count = 0
                for cid in target_chat_ids:
                    r = await send_telegram_bot_message(bot_token, cid, tg_text)
                    if r.get("sent"):
                        sent_count += 1
                tg_sent_live = {"sent": sent_count > 0, "recipients": sent_count}

        return {
            "inbound_message": inbound_msg.model_dump(mode="json"),
            "trace_message": trace_msg.model_dump(mode="json"),
            "email_reply": email_out.model_dump(mode="json"),
            "telegram_message": tg_msg.model_dump(mode="json"),
            "telegram_sent_live": tg_sent_live,
            "ticket_result": ticket_res,
        }

    async def execute_telegram_action(self, req: TelegramActionRequest) -> dict[str, Any]:
        tenant = self.db.get_tenant(req.tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found: {req.tenant_id}")
        support_email = tenant.policy.support_email or "support@shop.ru"

        if req.action in ("approve", "reject"):
            if not req.approval_id:
                raise ValueError("approval_id is required")
            appr = self.db.get_approval(req.approval_id)
            if not appr:
                raise ValueError("Approval not found")
            approve_flag = req.action == "approve"
            res = await self.orchestrator.decide_approval(
                req.approval_id,
                approve=approve_flag,
                expected_hash=req.approval_hash or appr.approval_hash,
                decided_by="owner_telegram",
            )
            new_state = "executed" if approve_flag else "rejected"
            self.db.update_channel_action_state(req.approval_id, new_state)

            amt_str = _fmt_rub(res.amount_rub)
            if approve_flag:
                tg_reply = self.db.append_channel_message(
                    tenant_id=req.tenant_id,
                    channel="telegram_owner",
                    direction="outbound",
                    sender=tenant.policy.telegram_bot_username or "@PayOpsGuardianBot",
                    subject=f"Выполнено · {amt_str}",
                    body=f"✅ Возврат {amt_str} проведён в ЮKassa. Чек 54-ФЗ зарегистрирован и отправлен покупателю.",
                    approval_id=req.approval_id,
                    amount_rub=res.amount_rub,
                    action_kind="info",
                    action_state="executed",
                )
                email_confirm = self.db.append_channel_message(
                    tenant_id=req.tenant_id,
                    channel="email",
                    direction="outbound",
                    sender=f"Операционист ЮKassa <{support_email}>",
                    subject=f"Возврат {amt_str} оформлен · Чек 54-ФЗ",
                    body=f"Здравствуйте! Возврат на сумму {amt_str} успешно проведён в ЮKassa. Фискальный чек возврата 54-ФЗ прикреплён к письму.",
                    approval_id=req.approval_id,
                    amount_rub=res.amount_rub,
                    action_kind="info",
                    action_state="executed",
                    metadata={"receipt_54fz": True, "source": "telegram_1click"},
                )
            else:
                tg_reply = self.db.append_channel_message(
                    tenant_id=req.tenant_id,
                    channel="telegram_owner",
                    direction="outbound",
                    sender=tenant.policy.telegram_bot_username or "@PayOpsGuardianBot",
                    subject="Отклонено владельцем",
                    body=f"❌ Операция на {amt_str} отклонена. Деньги остались на счёте, запись зафиксирована в журнале аудита.",
                    approval_id=req.approval_id,
                    amount_rub=res.amount_rub,
                    action_kind="info",
                    action_state="rejected",
                )
                email_confirm = None

            return {
                "status": new_state,
                "approval": res.model_dump(mode="json"),
                "telegram_reply": tg_reply.model_dump(mode="json"),
                "email_confirm": email_confirm.model_dump(mode="json") if email_confirm else None,
                "client_notified": await self.notify_client_decision(req.approval_id, approve_flag, res.amount_rub),
            }

        if req.action == "dunning_retry":
            if not req.payment_method_id or not req.amount_rub:
                raise ValueError("payment_method_id and amount_rub are required for dunning_retry")
            auto_res = await self.orchestrator.execute_autopayment(
                AutopaymentRequest(
                    tenant_id=req.tenant_id,
                    payment_method_id=req.payment_method_id,
                    amount_rub=req.amount_rub,
                    description=req.description or "Повторное списание подписки (Smart Dunning)",
                    customer_email=req.customer_email or tenant.policy.default_customer_email,
                )
            )
            amt_str = _fmt_rub(req.amount_rub)
            tg_reply = self.db.append_channel_message(
                tenant_id=req.tenant_id,
                channel="telegram_owner",
                direction="outbound",
                sender=tenant.policy.telegram_bot_username or "@PayOpsGuardianBot",
                subject=f"Добор выполнен · {amt_str}",
                body=f"✅ Повторный автоплатёж {amt_str} по сохранённой карте {req.payment_method_id} выполнен в ЮKassa с чеком 54-ФЗ.",
                amount_rub=req.amount_rub,
                action_kind="info",
                action_state="executed",
            )
            email_confirm = self.db.append_channel_message(
                tenant_id=req.tenant_id,
                channel="email",
                direction="outbound",
                sender=f"Операционист ЮKassa <{support_email}>",
                subject=f"Подписка продлена · Чек 54-ФЗ на {amt_str}",
                body=f"Здравствуйте! Оплата продления на {amt_str} успешно прошла, доступ активен. Фискальный чек 54-ФЗ отправлен на {req.customer_email or tenant.policy.default_customer_email}.",
                amount_rub=req.amount_rub,
                action_kind="info",
                action_state="executed",
                metadata={"receipt_54fz": True, "dunning": True},
            )
            return {
                "status": "executed",
                "dunning_result": auto_res,
                "telegram_reply": tg_reply.model_dump(mode="json"),
                "email_confirm": email_confirm.model_dump(mode="json"),
            }

        raise ValueError(f"Unknown telegram action: {req.action}")

    async def run_morning_brief(self, tenant_id: str) -> dict[str, Any]:
        tenant = self.db.get_tenant(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found: {tenant_id}")

        audit = await self.orchestrator.run_cfo_audit(tenant_id)
        m = audit.get("metrics") or {}
        candidates = audit.get("recovery_candidates") or []
        alerts = audit.get("compliance_54fz_alerts") or []

        lines = [
            f"☀️ Утренний CFO-бриф ({tenant.policy.morning_brief_time}) · {tenant.name}",
            f"• Чистая выручка: {_fmt_rub(m.get('net_rub'))} ({m.get('payments_succeeded', 0)} оплат)",
            f"• Доступно к добору (Smart Dunning): {_fmt_rub(m.get('failed_rub'))} ({len(candidates)} отмен)",
            f"• Чеки 54-ФЗ: {len(alerts)} проблем · риск штрафа ФНС до {_fmt_rub(m.get('fns_penalty_risk_rub'))}",
        ]
        if candidates:
            top = candidates[0]
            lines.append(
                f"\nРекомендация: списать {_fmt_rub(top.get('amount_rub'))} по {top.get('description')} в 1 клик."
            )

        body = "\n".join(lines)
        tg_msg = self.db.append_channel_message(
            tenant_id=tenant_id,
            channel="telegram_owner",
            direction="outbound",
            sender=tenant.policy.telegram_bot_username or "@PayOpsGuardianBot",
            subject=f"Утренний бриф {tenant.policy.morning_brief_time}",
            body=body,
            amount_rub=float(candidates[0].get("amount_rub")) if candidates else None,
            action_kind="dunning" if candidates and candidates[0].get("payment_method_id") else "morning_brief",
            action_state="pending" if candidates and candidates[0].get("payment_method_id") else "info",
            metadata={
                "metrics": m,
                "top_dunning": candidates[0] if candidates else None,
                "alerts_count": len(alerts),
            },
        )
        self.db.append_channel_message(
            tenant_id=tenant_id,
            channel="agent_trace",
            direction="system",
            sender="PayOps Routine 09:00",
            subject="Утренний обход ЮKassa",
            body="Проверены платежи, возвраты и чеки 54-ФЗ · сводка отправлена в Telegram.",
            action_kind="morning_brief",
            action_state="executed",
            metadata={
                "steps": [
                    {"title": "Платежи в ЮKassa", "status": "ok", "detail": f"Проверено платежей: {m.get('payments_total', 0)}, выручка {_fmt_rub(m.get('net_rub'))}"},
                    {"title": "Чеки 54-ФЗ", "status": "warn" if alerts else "ok", "detail": f"Отклонённых чеков ОФД: {len(alerts)} (риск {_fmt_rub(m.get('fns_penalty_risk_rub'))})"},
                    {"title": "Сводка в Telegram", "status": "ok", "detail": "Отправлена утренняя сводка с 1-клик кнопкой добора"},
                ]
            },
        )

        tg_sent_live: dict[str, Any] = {"sent": False, "reason": "demo_mode"}
        bot_token = self.db.get_tenant_telegram_token(tenant_id)
        if bot_token and tenant.policy.telegram_chat_id:
            tg_sent_live = await send_telegram_bot_message(
                bot_token, tenant.policy.telegram_chat_id, body
            )

        return {
            "audit": audit,
            "telegram_message": tg_msg.model_dump(mode="json"),
            "telegram_sent_live": tg_sent_live,
        }

    async def configure_channels(self, req: TelegramConfigRequest) -> dict[str, Any]:
        tenant = self.db.get_tenant(req.tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found: {req.tenant_id}")

        policy = tenant.policy.model_copy()
        if req.chat_id is not None:
            policy.telegram_chat_id = req.chat_id.strip()
        if req.support_email:
            policy.support_email = req.support_email.strip()
        if req.morning_brief_time:
            policy.morning_brief_time = req.morning_brief_time.strip()
        self.db.update_tenant_policy(req.tenant_id, policy)

        if req.bot_token.strip():
            self.db.set_tenant_telegram_token(req.tenant_id, req.bot_token.strip())

        test_result: dict[str, Any] = {"sent": False, "reason": "not_requested"}
        if req.send_test:
            tok = req.bot_token.strip() or self.db.get_tenant_telegram_token(req.tenant_id)
            if tok and policy.telegram_chat_id:
                test_result = await send_telegram_bot_message(
                    tok,
                    policy.telegram_chat_id,
                    f"✅ Операционист ЮKassa подключён к магазину «{tenant.name}» (ShopID {tenant.shop_id}). 1-клик подтверждения и утренний бриф ({policy.morning_brief_time}) будут приходить сюда.",
                )
            else:
                test_result = {"sent": False, "reason": "missing_bot_token_or_chat_id"}

        return {
            "tenant": self.db.get_tenant(req.tenant_id).model_dump(mode="json"),  # type: ignore[union-attr]
            "has_telegram_token": bool(self.db.get_tenant_telegram_token(req.tenant_id)),
            "test_result": test_result,
        }

    async def notify_client_decision(
        self, approval_id: str, approved: bool, amount_rub: float
    ) -> dict[str, Any]:
        """Push real-time decision + 54-FZ receipt confirmation back to the client's Telegram chat."""
        link = self.db.get_client_approval_link(approval_id)
        client_tok = settings.client_bot_token.strip()
        if not link or not client_tok:
            return {"sent": False, "reason": "no_client_link_or_token"}
        amt_str = _fmt_rub(amount_rub)
        if approved:
            text = (
                f"✅ Возврат {amt_str} одобрен и выполнен в ЮKassa!\n\n"
                f"• Фискальный чек возврата 54-ФЗ сформирован и зарегистрирован в ОФД.\n"
                f"• Деньги поступят на вашу карту в течение 1–3 рабочих дней."
            )
        else:
            text = (
                f"ℹ️ По вашему запросу на возврат {amt_str} владелец магазина принял решение об отказе. "
                f"Если у вас есть дополнительные документы, отправьте их в этот чат."
            )
        return await send_telegram_bot_message(client_tok, link["client_chat_id"], text)
