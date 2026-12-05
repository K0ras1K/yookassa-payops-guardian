from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.agent.llm import LLMClient
from app.agent.orchestrator import PayOpsOrchestrator
from app.channels import ChannelEngine, probe_yookassa_mcp
from app.client_bot import PayOpsClientSupportBot
from app.config import settings
from app.db import Database
from app.mcp.client import YooKassaMCPGateway
from app.mcp.server_proxy import handle_mcp_rpc
from app.telegram_bot import PayOpsTelegramBot
from app.models import (
    AutopaymentRequest,
    ChannelInboundRequest,
    MCPProbeRequest,
    SandboxInvoiceCreate,
    SandboxPaymentCreate,
    TelegramActionRequest,
    TelegramConfigRequest,
    TenantCreate,
    TenantPolicy,
    TicketRequest,
)
from app.rules.presets import PRESET_DESCRIPTIONS
from app.security.vault import TokenVault


class ApprovalDecisionBody(BaseModel):
    approve: bool
    approval_hash: str | None = None
    decided_by: str = "owner"


def create_app(db_path: str | None = None, default_mcp_token: str | None = None) -> FastAPI:
    vault = TokenVault(settings.payops_vault_master_key or None)
    db = Database(db_path or settings.payops_db_path, vault)
    db.seed_default_tenants(
        default_shop_id=settings.yookassa_default_shop_id,
        default_mcp_token=default_mcp_token if default_mcp_token is not None else settings.yookassa_default_mcp_token,
        default_mcp_url=settings.yookassa_mcp_url,
    )
    mcp_gateway = YooKassaMCPGateway(db)
    llm = LLMClient()
    orchestrator = PayOpsOrchestrator(db, mcp_gateway, llm)
    channels = ChannelEngine(db, orchestrator)
    telegram_bot = PayOpsTelegramBot(db, orchestrator, channels)
    client_bot = PayOpsClientSupportBot(db, channels)

    app = FastAPI(
        title="Операционист ЮKassa (PayOps Guardian)",
        version="0.1.0",
        description="Multi-tenant AI Payment Operations Agent & Deterministic Policy Firewall over YooKassa Hackathon MCP",
    )

    # Allow Origin: null (Harnessly sandboxed iframe views) as well as standard web clients
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.db = db
    app.state.mcp = mcp_gateway
    app.state.orchestrator = orchestrator
    app.state.channels = channels
    app.state.telegram_bot = telegram_bot
    app.state.client_bot = client_bot

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "tenants": len(db.list_tenants()),
            "llm_configured": llm.configured,
            "llm_model": llm.model if llm.configured else "deterministic_fallback",
        }

    # --- Streamable HTTP MCP Policy Firewall Server (for Harnessly .mcp.json) ---
    @app.post("/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        payload = await request.json()
        resp = await handle_mcp_rpc(payload, orchestrator)
        if resp is None:
            return Response(status_code=202)
        return Response(content=json.dumps(resp, ensure_ascii=False), media_type="application/json")

    # --- Tenants & 60-second Zero-Code Onboarding ---
    @app.get("/api/presets")
    async def get_presets() -> dict[str, Any]:
        return {k.value: v for k, v in PRESET_DESCRIPTIONS.items()}

    @app.get("/api/tenants")
    async def list_tenants() -> list[dict[str, Any]]:
        return [t.model_dump(mode="json") for t in db.list_tenants()]

    @app.post("/api/tenants", status_code=201)
    async def create_tenant(body: TenantCreate) -> dict[str, Any]:
        t = db.create_tenant(
            name=body.name,
            shop_id=body.shop_id,
            mode=body.mode,
            preset=body.preset,
            mcp_url=body.mcp_url,
            mcp_token=body.mcp_token,
            policy=body.policy,
        )
        return t.model_dump(mode="json")

    @app.patch("/api/tenants/{tenant_id}/policy")
    async def update_policy(tenant_id: str, policy: TenantPolicy) -> dict[str, Any]:
        updated = db.update_tenant_policy(tenant_id, policy)
        if not updated:
            raise HTTPException(status_code=404, detail="Tenant not found")
        return updated.model_dump(mode="json")

    @app.get("/api/tenants/{tenant_id}/mcp/tools")
    async def list_tenant_mcp_tools(tenant_id: str) -> dict[str, Any]:
        try:
            tools = await mcp_gateway.list_tools(tenant_id)
            return {"count": len(tools), "tools": tools}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    # --- Flagship Agent Flows ---
    @app.post("/api/tickets/process")
    async def process_ticket(body: TicketRequest) -> dict[str, Any]:
        try:
            return await orchestrator.process_ticket(body)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.get("/api/approvals")
    async def list_approvals(tenant_id: str | None = None) -> list[dict[str, Any]]:
        return [a.model_dump(mode="json") for a in db.list_approvals(tenant_id)]

    @app.post("/api/approvals/{approval_id}/decide")
    async def decide_approval(approval_id: str, body: ApprovalDecisionBody) -> dict[str, Any]:
        try:
            res = await orchestrator.decide_approval(
                approval_id,
                approve=body.approve,
                expected_hash=body.approval_hash,
                decided_by=body.decided_by,
            )
            db.update_channel_action_state(approval_id, "executed" if body.approve else "rejected")
            await channels.notify_client_decision(approval_id, body.approve, res.amount_rub)
            return res.model_dump(mode="json")
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/cfo/audit/{tenant_id}")
    async def cfo_audit(tenant_id: str) -> dict[str, Any]:
        try:
            return await orchestrator.run_cfo_audit(tenant_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.post("/api/dunning/autopayment")
    async def dunning_autopayment(body: AutopaymentRequest) -> dict[str, Any]:
        try:
            return await orchestrator.execute_autopayment(body)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    # --- Live Store Workbench (test payment / invoice creation on real ShopID 1548729) ---
    @app.post("/api/workbench/payment")
    async def workbench_payment(body: SandboxPaymentCreate) -> dict[str, Any]:
        try:
            return await orchestrator.create_test_payment(body)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.post("/api/workbench/invoice")
    async def workbench_invoice(body: SandboxInvoiceCreate) -> dict[str, Any]:
        try:
            return await orchestrator.create_test_invoice(body)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    # --- Live Channels: Email Inbound, Agent Trace, Telegram Owner 1-Click, Morning Routine & 60s Onboarding Probe ---
    @app.post("/api/onboarding/probe-mcp")
    async def onboarding_probe_mcp(body: MCPProbeRequest) -> dict[str, Any]:
        return await probe_yookassa_mcp(body.mcp_url, body.mcp_token)

    @app.get("/api/channels/messages")
    async def list_channel_messages(
        tenant_id: str, channel: str | None = None, limit: int = 80
    ) -> list[dict[str, Any]]:
        return [m.model_dump(mode="json") for m in db.list_channel_messages(tenant_id, channel=channel, limit=limit)]

    @app.post("/api/channels/inbound")
    async def channel_inbound(body: ChannelInboundRequest) -> dict[str, Any]:
        try:
            return await channels.process_inbound(body)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.post("/api/channels/telegram/action")
    async def channel_telegram_action(body: TelegramActionRequest) -> dict[str, Any]:
        try:
            return await channels.execute_telegram_action(body)
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.post("/api/channels/routine/morning/{tenant_id}")
    async def channel_morning_routine(tenant_id: str) -> dict[str, Any]:
        try:
            return await channels.run_morning_brief(tenant_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.post("/api/channels/telegram/config")
    async def channel_telegram_config(body: TelegramConfigRequest) -> dict[str, Any]:
        try:
            return await channels.configure_channels(body)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/channels/telegram/webhook/{tenant_id}")
    async def channel_telegram_webhook(tenant_id: str, request: Request) -> dict[str, Any]:
        payload = await request.json()
        cb = payload.get("callback_query") or {}
        data = str(cb.get("data") or "")
        if ":" in data:
            prefix, approval_id = data.split(":", 1)
            if prefix in ("ok", "no"):
                res = await channels.execute_telegram_action(
                    TelegramActionRequest(
                        tenant_id=tenant_id,
                        action="approve" if prefix == "ok" else "reject",
                        approval_id=approval_id,
                    )
                )
                return {"ok": True, "handled": True, "result": res}
        return {"ok": True, "handled": False}

    @app.get("/api/telegram/bot/status")
    async def telegram_bot_status() -> dict[str, Any]:
        uname = settings.telegram_bot_username.lstrip("@").strip()
        cuname = settings.client_bot_username.lstrip("@").strip()
        return {
            "enabled": bool(settings.telegram_bot_token.strip()),
            "bot_username": f"@{uname}" if uname else "",
            "bot_url": f"https://t.me/{uname}" if uname else "",
            "client_bot_enabled": bool(settings.client_bot_token.strip()),
            "client_bot_username": f"@{cuname}" if cuname else "",
            "client_bot_url": f"https://t.me/{cuname}" if cuname else "",
            "subscribers_count": len(db.list_telegram_subscribers()),
        }

    @app.post("/api/telegram/bot/webhook")
    async def telegram_bot_webhook(request: Request) -> dict[str, Any]:
        secret = settings.telegram_webhook_secret.strip()
        if secret:
            got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if got != secret:
                raise HTTPException(status_code=403, detail="Invalid webhook secret")
        update = await request.json()
        return await telegram_bot.handle_update(update)

    @app.post("/api/telegram/client-bot/webhook")
    async def telegram_client_bot_webhook(request: Request) -> dict[str, Any]:
        secret = settings.client_webhook_secret.strip()
        if secret:
            got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if got != secret:
                raise HTTPException(status_code=403, detail="Invalid webhook secret")
        update = await request.json()
        return await client_bot.handle_update(update)

    # --- Observability: Immutable Audit Ledger & Live MCP Inspector ---
    @app.get("/api/ledger")
    async def list_ledger(tenant_id: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
        return [e.model_dump(mode="json") for e in db.list_ledger(tenant_id, limit=limit)]

    @app.get("/api/mcp/logs")
    async def list_mcp_logs(tenant_id: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
        return [e.model_dump(mode="json") for e in db.list_mcp_logs(tenant_id, limit=limit)]

    @app.get("/api/mcp/stream")
    async def mcp_stream() -> StreamingResponse:
        queue = mcp_gateway.subscribe()

        async def event_gen():
            try:
                yield "event: connected\ndata: {\"status\":\"live\"}\n\n"
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=20.0)
                        yield f"event: mcp_call\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                mcp_gateway.unsubscribe(queue)

        return StreamingResponse(event_gen(), media_type="text/event-stream")

    # Serve built Harnessly/Web UI from ../ui when present (standalone Docker/server mode)
    ui_dir = Path(__file__).resolve().parents[2] / "ui"
    if ui_dir.is_dir() and (ui_dir / "index.html").is_file():
        assets_dir = ui_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        async def serve_root() -> FileResponse:
            return FileResponse(str(ui_dir / "index.html"))

    return app


app = create_app()
