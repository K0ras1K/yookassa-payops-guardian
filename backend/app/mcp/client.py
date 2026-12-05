from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx

from app.db import Database
from app.mcp.sandbox import SandboxMCPStore
from app.models import MCPLogEntry, TenantMode


class YooKassaMCPGateway:
    """Native MCP JSON-RPC client for https://mcp.yookassa.ru/hackathon.

    Retrieves encrypted per-tenant MCP tokens directly from TokenVault inside the gateway
    so raw tokens are never passed into LLM prompts or logged to disk.
    Broadcasts every live MCP call to SSE subscribers for the Live MCP Inspector UI.
    """

    def __init__(self, db: Database) -> None:
        self.db = db
        self.sandbox = SandboxMCPStore()
        self._subscribers: list[asyncio.Queue[dict[str, Any]]] = []
        self._rpc_id = 0

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    def _publish_event(self, entry: MCPLogEntry) -> None:
        payload = entry.model_dump()
        for q in list(self._subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    async def list_tools(self, tenant_id: str) -> list[dict[str, Any]]:
        tenant = self.db.get_tenant(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant {tenant_id} not found")
        if tenant.mode == TenantMode.SANDBOX or not tenant.has_token:
            return [
                {"name": n, "source": "sandbox"}
                for n in (
                    "create_payment",
                    "get_payment",
                    "get_payments",
                    "create_invoice",
                    "get_invoice",
                    "create_refund",
                    "get_refund",
                    "get_refunds",
                    "get_receipts",
                )
            ]

        token = self.db.get_tenant_token(tenant_id)
        self._rpc_id += 1
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                tenant.mcp_url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
                json={"jsonrpc": "2.0", "id": self._rpc_id, "method": "tools/list", "params": {}},
            )
            resp.raise_for_status()
            data = resp.json()
            return data.get("result", {}).get("tools", [])

    async def call_tool(self, tenant_id: str, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        tenant = self.db.get_tenant(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant {tenant_id} not found")

        t0 = time.monotonic()
        mode_str = tenant.mode.value

        if tenant.mode == TenantMode.SANDBOX or not tenant.has_token:
            try:
                result = self.sandbox.call_tool(tenant_id, tool_name, args)
                latency = int((time.monotonic() - t0) * 1000)
                entry = self.db.record_mcp_log(
                    tenant_id=tenant_id,
                    mode="sandbox",
                    tool_name=tool_name,
                    request_args=args,
                    response_ok=True,
                    latency_ms=latency,
                    response_preview=result,
                )
                self._publish_event(entry)
                return result
            except Exception as exc:
                latency = int((time.monotonic() - t0) * 1000)
                entry = self.db.record_mcp_log(
                    tenant_id=tenant_id,
                    mode="sandbox",
                    tool_name=tool_name,
                    request_args=args,
                    response_ok=False,
                    latency_ms=latency,
                    response_preview={"error": str(exc)},
                )
                self._publish_event(entry)
                raise

        token = self.db.get_tenant_token(tenant_id)
        self._rpc_id += 1
        rpc_payload = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": args},
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    tenant.mcp_url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=rpc_payload,
                )
                resp.raise_for_status()
                body = resp.json()
        except Exception as exc:
            latency = int((time.monotonic() - t0) * 1000)
            entry = self.db.record_mcp_log(
                tenant_id=tenant_id,
                mode=mode_str,
                tool_name=tool_name,
                request_args=args,
                response_ok=False,
                latency_ms=latency,
                response_preview={"error": str(exc)},
            )
            self._publish_event(entry)
            raise

        latency = int((time.monotonic() - t0) * 1000)
        if "error" in body:
            err_msg = body["error"].get("message", str(body["error"]))
            entry = self.db.record_mcp_log(
                tenant_id=tenant_id,
                mode=mode_str,
                tool_name=tool_name,
                request_args=args,
                response_ok=False,
                latency_ms=latency,
                response_preview={"rpc_error": body["error"]},
            )
            self._publish_event(entry)
            raise RuntimeError(f"MCP RPC error ({tool_name}): {err_msg}")

        res = body.get("result", {})
        is_err = bool(res.get("isError", False))
        parsed: dict[str, Any] = res.get("structuredContent") or {}
        if not parsed:
            content = res.get("content") or []
            for block in content:
                if block.get("type") == "text":
                    txt = block.get("text", "")
                    try:
                        parsed = json.loads(txt)
                    except Exception:
                        parsed = {"text": txt}
                    break

        entry = self.db.record_mcp_log(
            tenant_id=tenant_id,
            mode=mode_str,
            tool_name=tool_name,
            request_args=args,
            response_ok=not is_err,
            latency_ms=latency,
            response_preview=parsed,
        )
        self._publish_event(entry)

        if is_err:
            raise RuntimeError(f"MCP tool error ({tool_name}): {parsed}")
        return parsed
