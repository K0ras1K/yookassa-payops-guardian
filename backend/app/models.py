from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class TenantMode(str, Enum):
    LIVE_MCP = "live_mcp"
    SANDBOX = "sandbox"


class RulePresetId(str, Enum):
    EVENTS_FZ193 = "events_fz193"
    ECOMMERCE_14D = "ecommerce_14d"
    SAAS_DUNNING = "saas_dunning"


class PolicyDecision(str, Enum):
    AUTO_ALLOW = "AUTO_ALLOW"
    NEED_APPROVAL = "NEED_APPROVAL"
    DENY = "DENY"


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"


class TenantPolicy(BaseModel):
    auto_refund_limit_rub: float = Field(default=1500.0, ge=0.0, le=1_000_000.0)
    daily_auto_cap_rub: float = Field(default=10000.0, ge=0.0, le=10_000_000.0)
    allow_auto_dunning: bool = True
    require_approval_on_taint_injection: bool = True
    require_54fz_receipt: bool = True
    tax_system_code: int = Field(default=2, ge=1, le=6)
    default_vat_code: int = Field(default=1, ge=1, le=12)
    default_customer_email: str = "buyer@example.com"
    support_email: str = "support@shop.ru"
    telegram_chat_id: str = ""
    telegram_bot_username: str = "@PayOpsGuardianBot"
    morning_brief_time: str = "09:00"


class TenantCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    shop_id: str = Field(min_length=1, max_length=32)
    mode: TenantMode = TenantMode.LIVE_MCP
    preset: RulePresetId = RulePresetId.EVENTS_FZ193
    mcp_token: str = Field(default="", description="Stored encrypted in AES-256-GCM vault; never exposed")
    mcp_url: str = "https://mcp.yookassa.ru/hackathon"
    policy: TenantPolicy = Field(default_factory=TenantPolicy)


class TenantPublic(BaseModel):
    id: str
    name: str
    shop_id: str
    mode: TenantMode
    preset: RulePresetId
    mcp_url: str
    has_token: bool
    token_fingerprint: str
    policy: TenantPolicy
    created_at: datetime


class QuarantineResult(BaseModel):
    """Output of the tool-less quarantine parser for untrusted buyer input."""

    intent: str  # refund | upgrade_payment | receipt_question | subscription_retry | unknown
    payment_id: str | None = None
    order_ref: str | None = None
    requested_amount_rub: float | None = None
    days_until_event: int | None = None
    days_since_purchase: int | None = None
    customer_email: str | None = None
    reason_summary: str
    taint: bool = True
    injection_detected: bool = False
    injection_signals: list[str] = Field(default_factory=list)
    parser_source: str = "llm"  # llm | deterministic_fallback


class PolicyVerdict(BaseModel):
    decision: PolicyDecision
    reasons: list[str]
    approval_hash: str
    idempotency_key: str
    risk_level: str  # low | medium | high | critical
    max_refundable_rub: float | None = None
    daily_auto_used_rub: float = 0.0


class TicketRequest(BaseModel):
    tenant_id: str
    channel: str = "support_chat"
    buyer_name: str = "Покупатель"
    buyer_email: str = "buyer@example.com"
    message: str = Field(min_length=3, max_length=4000)
    payment_id: str | None = None
    days_until_event: int | None = None
    days_since_purchase: int | None = None


class ApprovalItem(BaseModel):
    id: str
    tenant_id: str
    tool_name: str
    arguments: dict[str, Any]
    approval_hash: str
    idempotency_key: str
    amount_rub: float
    risk_level: str
    summary: str
    reasons: list[str]
    injection_detected: bool = False
    status: ApprovalStatus
    created_at: str
    decided_at: str | None = None
    decided_by: str | None = None
    execution_result: dict[str, Any] | None = None


class AuditLedgerEntry(BaseModel):
    id: str
    tenant_id: str
    created_at: str
    actor: str
    action: str
    tool_name: str | None = None
    policy_decision: str | None = None
    approval_hash: str | None = None
    details: dict[str, Any]


class MCPLogEntry(BaseModel):
    id: str
    tenant_id: str
    created_at: str
    mode: str
    tool_name: str
    request_args: dict[str, Any]
    response_ok: bool
    latency_ms: int
    response_preview: dict[str, Any]


class SandboxPaymentCreate(BaseModel):
    tenant_id: str
    amount_rub: float = Field(gt=0.0, le=500_000.0)
    description: str = Field(min_length=2, max_length=128)
    customer_email: str = "buyer@example.com"
    save_payment_method: str | None = Field(default="optional", pattern="^(required|optional|none)$")
    item_description: str | None = None


class SandboxInvoiceCreate(BaseModel):
    tenant_id: str
    amount_rub: float = Field(gt=0.0, le=500_000.0)
    description: str = Field(min_length=2, max_length=128)
    customer_email: str = "buyer@example.com"
    item_description: str = "Оплата заказа"
    expires_hours: int = Field(default=24, ge=1, le=720)


class AutopaymentRequest(BaseModel):
    tenant_id: str
    payment_method_id: str = Field(min_length=5, max_length=128)
    amount_rub: float = Field(gt=0.0, le=500_000.0)
    description: str = Field(min_length=2, max_length=128)
    customer_email: str = "buyer@example.com"
    reason: str = "Smart Dunning retry"


class ChannelMessage(BaseModel):
    id: str
    tenant_id: str
    channel: str  # email | telegram_owner | agent_trace
    direction: str  # inbound | outbound | system
    sender: str
    subject: str = ""
    body: str
    approval_id: str | None = None
    approval_hash: str | None = None
    amount_rub: float | None = None
    action_kind: str | None = None  # approval | dunning | morning_brief | info
    action_state: str = "info"  # pending | executed | rejected | info
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ChannelInboundRequest(BaseModel):
    tenant_id: str
    channel: str = "email"
    sender_name: str = "Покупатель"
    sender_email: str = "buyer@example.com"
    subject: str = "Обращение по заказу"
    body: str = Field(min_length=3, max_length=4000)
    payment_id: str | None = None
    days_until_event: int | None = None
    days_since_purchase: int | None = None


class TelegramActionRequest(BaseModel):
    tenant_id: str
    action: str  # approve | reject | dunning_retry
    approval_id: str | None = None
    approval_hash: str | None = None
    payment_method_id: str | None = None
    amount_rub: float | None = None
    description: str | None = None
    customer_email: str | None = None


class TelegramConfigRequest(BaseModel):
    tenant_id: str
    bot_token: str = ""
    chat_id: str = ""
    support_email: str = ""
    morning_brief_time: str = "09:00"
    send_test: bool = False


class MCPProbeRequest(BaseModel):
    mcp_url: str = "https://mcp.yookassa.ru/hackathon"
    mcp_token: str = Field(min_length=4, max_length=512)
