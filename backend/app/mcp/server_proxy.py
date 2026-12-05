from __future__ import annotations

import json
from typing import Any

from app.agent.orchestrator import PayOpsOrchestrator
from app.models import AutopaymentRequest, TicketRequest

MCP_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "payops_list_tenants",
        "description": "Показать подключённые магазины ЮKassa (тенанты), их пресеты правил и лимиты Policy Firewall.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "payops_cfo_audit",
        "description": "Запустить AI-CFO аудит магазина через MCP ЮKassa (get_payments, get_refunds, get_receipts): выручка, 54-ФЗ Guard и Smart Revenue Recovery.",
        "inputSchema": {
            "type": "object",
            "properties": {"tenant_id": {"type": "string", "description": "ID тенанта (по умолчанию tenant-events-live)"}},
        },
    },
    {
        "name": "payops_process_ticket",
        "description": "Разобрать входящее обращение покупателя через карантинный парсер и Policy Firewall (защита от Prompt Injection, расчёт возврата по ФЗ-193/E-com/SaaS, чек 54-ФЗ).",
        "inputSchema": {
            "type": "object",
            "required": ["message"],
            "properties": {
                "tenant_id": {"type": "string"},
                "message": {"type": "string", "description": "Сырое сообщение покупателя (помечается taint=untrusted)"},
                "payment_id": {"type": "string"},
                "days_until_event": {"type": "integer"},
                "buyer_email": {"type": "string"},
            },
        },
    },
    {
        "name": "payops_list_approvals",
        "description": "Показать очередь операций, ожидающих 1-клик подтверждения владельца (с SHA-256 хэшами).",
        "inputSchema": {
            "type": "object",
            "properties": {"tenant_id": {"type": "string"}},
        },
    },
    {
        "name": "payops_autopayment_retry",
        "description": "Выполнить повторный автоплатёж Smart Dunning по сохранённому payment_method_id с чеком 54-ФЗ через Policy Firewall.",
        "inputSchema": {
            "type": "object",
            "required": ["payment_method_id", "amount_rub", "description"],
            "properties": {
                "tenant_id": {"type": "string"},
                "payment_method_id": {"type": "string"},
                "amount_rub": {"type": "number"},
                "description": {"type": "string"},
                "customer_email": {"type": "string"},
            },
        },
    },
]


async def handle_mcp_rpc(payload: dict[str, Any], orchestrator: PayOpsOrchestrator) -> dict[str, Any] | None:
    """Stateless Streamable HTTP MCP endpoint for Harnessly and any MCP-compatible host."""
    rpc_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "yookassa-payops-guardian",
                    "version": "0.1.0",
                    "title": "Операционист ЮKassa (PayOps Guardian Policy Firewall MCP)",
                },
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": MCP_TOOLS_SPEC}}

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        tenant_id = args.get("tenant_id") or "tenant-events-live"
        try:
            if name == "payops_list_tenants":
                data: Any = [t.model_dump(mode="json") for t in orchestrator.db.list_tenants()]
            elif name == "payops_cfo_audit":
                data = await orchestrator.run_cfo_audit(tenant_id)
            elif name == "payops_process_ticket":
                data = await orchestrator.process_ticket(
                    TicketRequest(
                        tenant_id=tenant_id,
                        message=str(args["message"]),
                        payment_id=args.get("payment_id"),
                        days_until_event=args.get("days_until_event"),
                        buyer_email=args.get("buyer_email") or "buyer@example.com",
                    )
                )
            elif name == "payops_list_approvals":
                data = [a.model_dump(mode="json") for a in orchestrator.db.list_approvals(tenant_id)]
            elif name == "payops_autopayment_retry":
                data = await orchestrator.execute_autopayment(
                    AutopaymentRequest(
                        tenant_id=tenant_id,
                        payment_method_id=str(args["payment_method_id"]),
                        amount_rub=float(args["amount_rub"]),
                        description=str(args["description"]),
                        customer_email=args.get("customer_email") or "buyer@example.com",
                    )
                )
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }

            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "structuredContent": data if isinstance(data, dict) else {"items": data},
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
