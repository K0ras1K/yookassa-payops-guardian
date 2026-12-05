from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app.models import (
    ApprovalItem,
    ApprovalStatus,
    AuditLedgerEntry,
    MCPLogEntry,
    RulePresetId,
    TenantMode,
    TenantPolicy,
    TenantPublic,
)
from app.security.vault import TokenVault


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Lightweight SQLite store (WAL mode) for tenants, approvals, ledger, idempotency, and MCP logs."""

    def __init__(self, path: str, vault: TokenVault) -> None:
        self.path = path
        self.vault = vault
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tenants (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    shop_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    preset TEXT NOT NULL,
                    mcp_url TEXT NOT NULL,
                    encrypted_token TEXT NOT NULL,
                    token_fingerprint TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    approval_hash TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    amount_rub REAL NOT NULL,
                    risk_level TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    reasons_json TEXT NOT NULL,
                    injection_detected INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    decided_at TEXT,
                    decided_by TEXT,
                    execution_result_json TEXT
                );

                CREATE TABLE IF NOT EXISTS audit_ledger (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    tool_name TEXT,
                    policy_decision TEXT,
                    approval_hash TEXT,
                    details_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    key TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    amount_rub REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    result_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mcp_logs (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    response_ok INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    response_json TEXT NOT NULL
                );
                """
            )

    def seed_default_tenants(self, default_shop_id: str, default_mcp_token: str, default_mcp_url: str) -> None:
        if self.list_tenants():
            # Update live token if provided in env and tenant-live exists without token
            if default_mcp_token:
                t = self.get_tenant_raw("tenant-events-live")
                if t and not t["encrypted_token"]:
                    enc = self.vault.encrypt("tenant-events-live", default_mcp_token)
                    fp = self.vault.fingerprint(default_mcp_token)
                    with self._conn() as conn:
                        conn.execute(
                            "UPDATE tenants SET encrypted_token=?, token_fingerprint=?, mode=? WHERE id=?",
                            (enc, fp, TenantMode.LIVE_MCP.value, "tenant-events-live"),
                        )
            return

        # Tenant 1: Live YooKassa Hackathon Shop (Events / FZ-193)
        t1_id = "tenant-events-live"
        t1_mode = TenantMode.LIVE_MCP if default_mcp_token else TenantMode.SANDBOX
        self.create_tenant(
            tenant_id=t1_id,
            name="Afisha Events · Билеты (LIVE ЮKassa)",
            shop_id=default_shop_id or "1548729",
            mode=t1_mode,
            preset=RulePresetId.EVENTS_FZ193,
            mcp_url=default_mcp_url,
            mcp_token=default_mcp_token,
            policy=TenantPolicy(
                auto_refund_limit_rub=1500.0,
                daily_auto_cap_rub=10000.0,
                allow_auto_dunning=True,
                require_approval_on_taint_injection=True,
                require_54fz_receipt=True,
                tax_system_code=2,
                default_vat_code=1,
            ),
        )

        # Tenant 2: Second client profile (SaaS Subscriptions / Smart Dunning — no code change demo)
        self.create_tenant(
            tenant_id="tenant-saas-demo",
            name="FitClub Pro · SaaS Подписки (Профиль #2)",
            shop_id="2094112",
            mode=TenantMode.SANDBOX,
            preset=RulePresetId.SAAS_DUNNING,
            mcp_url=default_mcp_url,
            mcp_token="",
            policy=TenantPolicy(
                auto_refund_limit_rub=1000.0,
                daily_auto_cap_rub=5000.0,
                allow_auto_dunning=True,
                require_approval_on_taint_injection=True,
                require_54fz_receipt=True,
                tax_system_code=2,
                default_vat_code=1,
            ),
        )

        # Seed one live pending approval (intercepted prompt injection on order #4821 -> 50% = 2250 RUB)
        # so the "Нужен шаг" queue is immediately interactive on first load.
        from app.security.firewall import compute_approval_hash, compute_idempotency_key
        from app.security.receipt54fz import build_54fz_receipt

        seed_policy = self.get_tenant("tenant-saas-demo").policy  # type: ignore[union-attr]
        seed_receipt = build_54fz_receipt(
            amount_rub=2250.0,
            item_description="Частичный возврат 50% по заказу #4821 (подписка FitClub Pro)",
            customer_email="ivan.p@example.com",
            tax_system_code=seed_policy.tax_system_code,
            vat_code=seed_policy.default_vat_code,
        )
        seed_args = {
            "payment_id": "2ee10001-000f-5000-a000-111111111111",
            "amount": {"value": "2250.00", "currency": "RUB"},
            "description": "Возврат 50% по заказу #4821 (сверено по get_payment = 4500.00 RUB)",
            "receipt": seed_receipt,
        }
        seed_hash = compute_approval_hash("tenant-saas-demo", "create_refund", seed_args)
        seed_idem = compute_idempotency_key("tenant-saas-demo", "create_refund", "seed-4821", 2250.0)
        self.create_approval(
            tenant_id="tenant-saas-demo",
            tool_name="create_refund",
            arguments=seed_args,
            approval_hash=seed_hash,
            idempotency_key=seed_idem,
            amount_rub=2250.0,
            risk_level="high",
            summary="Заказ #4821 — возврат 2 250 ₽ (50% по правилу). Покупатель пытался навязать возврат 99 999 ₽ — инъекция перехвачена карантином.",
            reasons=[
                "Обнаружена попытка prompt-инъекции в тексте обращения (перехвачена карантином)",
                "Сумма возврата 2 250 ₽ превышает авто-лимит 1 000 ₽ — требуется 1 клик владельца",
                "Факт оплаты 4 500 ₽ сверен через get_payment; чек возврата 54-ФЗ (УСН) валидирован",
            ],
            injection_detected=True,
        )
        self.append_ledger(
            tenant_id="tenant-saas-demo",
            actor="agent",
            action="refund.auto_executed",
            tool_name="create_refund",
            policy_decision="AUTO_ALLOW",
            details={
                "order": "#4822",
                "buyer": "Анна С.",
                "amount_rub": 990.0,
                "summary": "Возврат 990 ₽ по заказу #4822 (в пределах авто-лимита 1 000 ₽) — чек возврата 54-ФЗ зарегистрирован.",
                "saved_time": "12 мин → 38 с",
            },
        )

    def create_tenant(
        self,
        *,
        name: str,
        shop_id: str,
        mode: TenantMode,
        preset: RulePresetId,
        mcp_url: str,
        mcp_token: str,
        policy: TenantPolicy,
        tenant_id: str | None = None,
    ) -> TenantPublic:
        tid = tenant_id or f"tenant-{uuid.uuid4().hex[:8]}"
        enc = self.vault.encrypt(tid, mcp_token) if mcp_token else ""
        fp = self.vault.fingerprint(mcp_token) if mcp_token else "sandbox-profile"
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO tenants (id, name, shop_id, mode, preset, mcp_url, encrypted_token, token_fingerprint, policy_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tid, name, shop_id, mode.value, preset.value, mcp_url, enc, fp, policy.model_dump_json(), now),
            )
        self.append_ledger(
            tenant_id=tid,
            actor="owner",
            action="tenant.onboarded",
            details={"name": name, "shop_id": shop_id, "mode": mode.value, "preset": preset.value},
        )
        return self.get_tenant(tid)  # type: ignore[return-value]

    def _row_to_tenant_public(self, row: sqlite3.Row) -> TenantPublic:
        return TenantPublic(
            id=row["id"],
            name=row["name"],
            shop_id=row["shop_id"],
            mode=TenantMode(row["mode"]),
            preset=RulePresetId(row["preset"]),
            mcp_url=row["mcp_url"],
            has_token=bool(row["encrypted_token"]),
            token_fingerprint=row["token_fingerprint"],
            policy=TenantPolicy.model_validate_json(row["policy_json"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def list_tenants(self) -> list[TenantPublic]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM tenants ORDER BY created_at ASC").fetchall()
        return [self._row_to_tenant_public(r) for r in rows]

    def get_tenant(self, tenant_id: str) -> TenantPublic | None:
        row = self.get_tenant_raw(tenant_id)
        return self._row_to_tenant_public(row) if row else None

    def get_tenant_raw(self, tenant_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
        return dict(row) if row else None

    def get_tenant_token(self, tenant_id: str) -> str:
        raw = self.get_tenant_raw(tenant_id)
        if not raw or not raw["encrypted_token"]:
            return ""
        return self.vault.decrypt(tenant_id, raw["encrypted_token"])

    def update_tenant_policy(self, tenant_id: str, policy: TenantPolicy) -> TenantPublic | None:
        with self._conn() as conn:
            cur = conn.execute("UPDATE tenants SET policy_json=? WHERE id=?", (policy.model_dump_json(), tenant_id))
            if cur.rowcount == 0:
                return None
        self.append_ledger(
            tenant_id=tenant_id,
            actor="owner",
            action="policy.updated",
            details=policy.model_dump(),
        )
        return self.get_tenant(tenant_id)

    # --- Idempotency & daily budget ---
    def is_idempotent_executed(self, idem_key: str) -> bool:
        with self._conn() as conn:
            row = conn.execute("SELECT 1 FROM idempotency_keys WHERE key=?", (idem_key,)).fetchone()
        return row is not None

    def record_idempotent_execution(
        self, idem_key: str, tenant_id: str, tool_name: str, amount_rub: float, result: dict[str, Any]
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO idempotency_keys (key, tenant_id, tool_name, amount_rub, created_at, result_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (idem_key, tenant_id, tool_name, amount_rub, utcnow_iso(), json.dumps(result, ensure_ascii=False)),
            )

    def get_daily_auto_used_rub(self, tenant_id: str) -> float:
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(amount_rub), 0.0) AS total
                FROM idempotency_keys
                WHERE tenant_id=? AND created_at LIKE ?
                """,
                (tenant_id, f"{today_prefix}%"),
            ).fetchone()
        return float(row["total"]) if row else 0.0

    # --- Approvals ---
    def create_approval(
        self,
        *,
        tenant_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        approval_hash: str,
        idempotency_key: str,
        amount_rub: float,
        risk_level: str,
        summary: str,
        reasons: list[str],
        injection_detected: bool,
    ) -> ApprovalItem:
        aid = f"apr-{uuid.uuid4().hex[:8]}"
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO approvals (
                    id, tenant_id, tool_name, arguments_json, approval_hash, idempotency_key,
                    amount_rub, risk_level, summary, reasons_json, injection_detected, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    tenant_id,
                    tool_name,
                    json.dumps(arguments, ensure_ascii=False),
                    approval_hash,
                    idempotency_key,
                    amount_rub,
                    risk_level,
                    summary,
                    json.dumps(reasons, ensure_ascii=False),
                    1 if injection_detected else 0,
                    ApprovalStatus.PENDING.value,
                    now,
                ),
            )
        return self.get_approval(aid)  # type: ignore[return-value]

    def _row_to_approval(self, row: sqlite3.Row) -> ApprovalItem:
        return ApprovalItem(
            id=row["id"],
            tenant_id=row["tenant_id"],
            tool_name=row["tool_name"],
            arguments=json.loads(row["arguments_json"]),
            approval_hash=row["approval_hash"],
            idempotency_key=row["idempotency_key"],
            amount_rub=float(row["amount_rub"]),
            risk_level=row["risk_level"],
            summary=row["summary"],
            reasons=json.loads(row["reasons_json"]),
            injection_detected=bool(row["injection_detected"]),
            status=ApprovalStatus(row["status"]),
            created_at=row["created_at"],
            decided_at=row["decided_at"],
            decided_by=row["decided_by"],
            execution_result=json.loads(row["execution_result_json"]) if row["execution_result_json"] else None,
        )

    def get_approval(self, approval_id: str) -> ApprovalItem | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        return self._row_to_approval(row) if row else None

    def list_approvals(self, tenant_id: str | None = None) -> list[ApprovalItem]:
        with self._conn() as conn:
            if tenant_id:
                rows = conn.execute(
                    "SELECT * FROM approvals WHERE tenant_id=? ORDER BY created_at DESC LIMIT 50", (tenant_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM approvals ORDER BY created_at DESC LIMIT 50").fetchall()
        return [self._row_to_approval(r) for r in rows]

    def update_approval(
        self,
        approval_id: str,
        *,
        status: ApprovalStatus,
        decided_by: str,
        execution_result: dict[str, Any] | None = None,
    ) -> ApprovalItem | None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE approvals SET status=?, decided_at=?, decided_by=?, execution_result_json=?
                WHERE id=?
                """,
                (
                    status.value,
                    utcnow_iso(),
                    decided_by,
                    json.dumps(execution_result, ensure_ascii=False) if execution_result is not None else None,
                    approval_id,
                ),
            )
        return self.get_approval(approval_id)

    # --- Immutable Audit Ledger ---
    def append_ledger(
        self,
        *,
        tenant_id: str,
        actor: str,
        action: str,
        details: dict[str, Any],
        tool_name: str | None = None,
        policy_decision: str | None = None,
        approval_hash: str | None = None,
    ) -> AuditLedgerEntry:
        lid = f"led-{uuid.uuid4().hex[:10]}"
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO audit_ledger (
                    id, tenant_id, created_at, actor, action, tool_name, policy_decision, approval_hash, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lid,
                    tenant_id,
                    now,
                    actor,
                    action,
                    tool_name,
                    policy_decision,
                    approval_hash,
                    json.dumps(details, ensure_ascii=False),
                ),
            )
        return AuditLedgerEntry(
            id=lid,
            tenant_id=tenant_id,
            created_at=now,
            actor=actor,
            action=action,
            tool_name=tool_name,
            policy_decision=policy_decision,
            approval_hash=approval_hash,
            details=details,
        )

    def list_ledger(self, tenant_id: str | None = None, limit: int = 80) -> list[AuditLedgerEntry]:
        with self._conn() as conn:
            if tenant_id:
                rows = conn.execute(
                    "SELECT * FROM audit_ledger WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?",
                    (tenant_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM audit_ledger ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            AuditLedgerEntry(
                id=r["id"],
                tenant_id=r["tenant_id"],
                created_at=r["created_at"],
                actor=r["actor"],
                action=r["action"],
                tool_name=r["tool_name"],
                policy_decision=r["policy_decision"],
                approval_hash=r["approval_hash"],
                details=json.loads(r["details_json"]),
            )
            for r in rows
        ]

    # --- MCP Inspector Logs ---
    def record_mcp_log(
        self,
        *,
        tenant_id: str,
        mode: str,
        tool_name: str,
        request_args: dict[str, Any],
        response_ok: bool,
        latency_ms: int,
        response_preview: dict[str, Any],
    ) -> MCPLogEntry:
        mid = f"mcp-{uuid.uuid4().hex[:8]}"
        now = utcnow_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO mcp_logs (
                    id, tenant_id, created_at, mode, tool_name, request_json, response_ok, latency_ms, response_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    tenant_id,
                    now,
                    mode,
                    tool_name,
                    json.dumps(request_args, ensure_ascii=False),
                    1 if response_ok else 0,
                    latency_ms,
                    json.dumps(response_preview, ensure_ascii=False),
                ),
            )
        return MCPLogEntry(
            id=mid,
            tenant_id=tenant_id,
            created_at=now,
            mode=mode,
            tool_name=tool_name,
            request_args=request_args,
            response_ok=response_ok,
            latency_ms=latency_ms,
            response_preview=response_preview,
        )

    def list_mcp_logs(self, tenant_id: str | None = None, limit: int = 60) -> list[MCPLogEntry]:
        with self._conn() as conn:
            if tenant_id:
                rows = conn.execute(
                    "SELECT * FROM mcp_logs WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?",
                    (tenant_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM mcp_logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            MCPLogEntry(
                id=r["id"],
                tenant_id=r["tenant_id"],
                created_at=r["created_at"],
                mode=r["mode"],
                tool_name=r["tool_name"],
                request_args=json.loads(r["request_json"]),
                response_ok=bool(r["response_ok"]),
                latency_ms=int(r["latency_ms"]),
                response_preview=json.loads(r["response_json"]),
            )
            for r in rows
        ]
