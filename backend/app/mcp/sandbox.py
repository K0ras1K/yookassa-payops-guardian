from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


def _iso(hours_ago: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class SandboxMCPStore:
    """In-memory sandbox emulating all 9 YooKassa Hackathon MCP tools for secondary client profiles.

    Lets judges switch between the LIVE YooKassa hackathon store (ShopID 1548729) and a second
    multi-tenant client profile (e.g., FitClub SaaS with recurring failed payments & canceled receipts)
    without changing a single line of code.
    """

    def __init__(self) -> None:
        self._stores: dict[str, dict[str, Any]] = {}

    def _ensure_tenant(self, tenant_id: str) -> dict[str, Any]:
        if tenant_id in self._stores:
            return self._stores[tenant_id]

        p1 = "2ee10001-000f-5000-a000-111111111111"
        p2 = "2ee10002-000f-5000-a000-222222222222"
        p3 = "2ee10003-000f-5000-a000-333333333333"
        p4 = "2ee10004-000f-5000-a000-444444444444"
        p5 = "2ee10005-000f-5000-a000-555555555555"

        payments = {
            p1: {
                "id": p1,
                "status": "succeeded",
                "amount": {"value": "4500.00", "currency": "RUB"},
                "description": "Подписка FitClub Pro (Квартал) · Заказ #4821",
                "created_at": _iso(72),
                "paid": True,
                "payment_method": {"type": "bank_card", "id": "pm-saved-4821-visa"},
                "payment_method_id": "pm-saved-4821-visa",
                "customer_email": "ivan.petrov@example.com",
            },
            p2: {
                "id": p2,
                "status": "succeeded",
                "amount": {"value": "990.00", "currency": "RUB"},
                "description": "Подписка FitClub Старт (Месяц) · Заказ #4822",
                "created_at": _iso(24),
                "paid": True,
                "payment_method": {"type": "sbp", "id": "pm-sbp-4822"},
                "payment_method_id": None,
                "customer_email": "anna.smirnova@example.com",
            },
            p3: {
                "id": p3,
                "status": "canceled",
                "amount": {"value": "1990.00", "currency": "RUB"},
                "description": "Продление FitClub Pro (Месяц) · Заказ #4823",
                "created_at": _iso(10),
                "paid": False,
                "payment_method": {"type": "bank_card", "id": "pm-saved-4823-mir"},
                "payment_method_id": "pm-saved-4823-mir",
                "cancellation_details": {"party": "issuer", "reason": "insufficient_funds"},
                "customer_email": "dmitry.k@example.com",
            },
            p4: {
                "id": p4,
                "status": "canceled",
                "amount": {"value": "2990.00", "currency": "RUB"},
                "description": "Продление FitClub VIP (Месяц) · Заказ #4824",
                "created_at": _iso(6),
                "paid": False,
                "payment_method": {"type": "bank_card", "id": "pm-expired-4824"},
                "payment_method_id": None,
                "cancellation_details": {"party": "issuer", "reason": "expired_card"},
                "customer_email": "olga.v@example.com",
            },
            p5: {
                "id": p5,
                "status": "succeeded",
                "amount": {"value": "6900.00", "currency": "RUB"},
                "description": "Годовой абонемент FitClub · Заказ #4825",
                "created_at": _iso(4),
                "paid": True,
                "payment_method": {"type": "bank_card", "id": "pm-saved-4825-mc"},
                "payment_method_id": "pm-saved-4825-mc",
                "customer_email": "sergey.m@example.com",
            },
        }

        receipts = [
            {
                "id": "rcpt-001",
                "type": "payment",
                "payment_id": p1,
                "status": "succeeded",
                "fiscal_document_number": "14821",
                "fiscal_storage_number": "9960440300682411",
                "fiscal_attribute": "3284910421",
                "registered_at": _iso(72),
                "tax_system_code": 2,
                "items": [
                    {
                        "description": "Подписка FitClub Pro (Квартал)",
                        "amount": {"value": "4500.00", "currency": "RUB"},
                        "quantity": 1,
                        "vat_code": 1,
                    }
                ],
            },
            {
                "id": "rcpt-002",
                "type": "payment",
                "payment_id": p2,
                "status": "succeeded",
                "fiscal_document_number": "14822",
                "fiscal_storage_number": "9960440300682411",
                "fiscal_attribute": "3284910499",
                "registered_at": _iso(24),
                "tax_system_code": 2,
                "items": [
                    {
                        "description": "Подписка FitClub Старт (Месяц)",
                        "amount": {"value": "990.00", "currency": "RUB"},
                        "quantity": 1,
                        "vat_code": 1,
                    }
                ],
            },
            {
                "id": "rcpt-005-err",
                "type": "payment",
                "payment_id": p5,
                "status": "canceled",
                "tax_system_code": 2,
                "items": [
                    {
                        "description": "Годовой абонемент FitClub",
                        "amount": {"value": "6900.00", "currency": "RUB"},
                        "quantity": 1,
                        "vat_code": 1,
                    }
                ],
            },
        ]

        self._stores[tenant_id] = {
            "payments": payments,
            "refunds": {},
            "invoices": {},
            "receipts": receipts,
        }
        return self._stores[tenant_id]

    def call_tool(self, tenant_id: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        store = self._ensure_tenant(tenant_id)

        if tool_name == "get_payments":
            items = list(store["payments"].values())
            status = arguments.get("status")
            if status:
                items = [p for p in items if p["status"] == status]
            limit = int(arguments.get("limit", 20))
            return {"items": items[:limit]}

        if tool_name == "get_payment":
            pid = arguments["id"]
            p = store["payments"].get(pid)
            if not p:
                raise ValueError(f"Payment {pid} not found in sandbox")
            return p

        if tool_name == "create_payment":
            pid = str(uuid.uuid4())
            is_auto = bool(arguments.get("payment_method_id"))
            status = "succeeded" if is_auto else "pending"
            saved_id = f"pm-saved-{pid[:8]}" if arguments.get("save_payment_method") in ("required", "optional") else arguments.get("payment_method_id")
            payment = {
                "id": pid,
                "status": status,
                "amount": arguments["amount"],
                "description": arguments.get("description", ""),
                "created_at": _iso(0),
                "paid": is_auto,
                "payment_method_id": saved_id,
                "confirmation": None if is_auto else {"type": "redirect", "confirmation_url": f"https://yoomoney.ru/checkout/payments/v2/contract?orderId={pid}"},
            }
            store["payments"][pid] = payment
            if arguments.get("receipt") and is_auto:
                store["receipts"].append(
                    {
                        "id": f"rcpt-{uuid.uuid4().hex[:8]}",
                        "type": "payment",
                        "payment_id": pid,
                        "status": "succeeded",
                        "fiscal_document_number": str(15000 + len(store["receipts"])),
                        "fiscal_storage_number": "9960440300682411",
                        "fiscal_attribute": uuid.uuid4().hex[:10],
                        "registered_at": _iso(0),
                        "items": arguments["receipt"].get("items", []),
                    }
                )
            return payment

        if tool_name == "create_invoice":
            iid = str(uuid.uuid4())
            inv = {
                "id": iid,
                "status": "pending",
                "amount": arguments["amount"],
                "cart": arguments.get("cart", []),
                "expires_at": arguments.get("expires_at"),
                "description": arguments.get("description", ""),
                "delivery_method": {"type": "self", "url": f"https://yookassa.ru/invoices/{iid}"},
                "created_at": _iso(0),
            }
            store["invoices"][iid] = inv
            return inv

        if tool_name == "get_invoice":
            iid = arguments["id"]
            inv = store["invoices"].get(iid)
            if not inv:
                raise ValueError(f"Invoice {iid} not found")
            return inv

        if tool_name == "create_refund":
            rid = str(uuid.uuid4())
            pid = arguments["payment_id"]
            ref = {
                "id": rid,
                "payment_id": pid,
                "status": "succeeded",
                "amount": arguments["amount"],
                "created_at": _iso(0),
                "description": arguments.get("description", ""),
            }
            store["refunds"][rid] = ref
            if arguments.get("receipt"):
                store["receipts"].append(
                    {
                        "id": f"rcpt-ref-{uuid.uuid4().hex[:6]}",
                        "type": "refund",
                        "payment_id": pid,
                        "refund_id": rid,
                        "status": "succeeded",
                        "fiscal_document_number": str(16000 + len(store["receipts"])),
                        "fiscal_storage_number": "9960440300682411",
                        "fiscal_attribute": uuid.uuid4().hex[:10],
                        "registered_at": _iso(0),
                        "items": arguments["receipt"].get("items", []),
                    }
                )
            return ref

        if tool_name == "get_refunds":
            items = list(store["refunds"].values())
            pid = arguments.get("payment_id")
            if pid:
                items = [r for r in items if r["payment_id"] == pid]
            return {"items": items}

        if tool_name == "get_refund":
            rid = arguments["id"]
            r = store["refunds"].get(rid)
            if not r:
                raise ValueError(f"Refund {rid} not found")
            return r

        if tool_name == "get_receipts":
            items = list(store["receipts"])
            pid = arguments.get("payment_id")
            rid = arguments.get("refund_id")
            status = arguments.get("status")
            if pid:
                items = [c for c in items if c.get("payment_id") == pid]
            if rid:
                items = [c for c in items if c.get("refund_id") == rid]
            if status:
                items = [c for c in items if c.get("status") == status]
            return {"items": items}

        raise ValueError(f"Unsupported MCP tool: {tool_name}")
