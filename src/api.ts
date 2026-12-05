export interface TenantPolicy {
  auto_refund_limit_rub: number;
  daily_auto_cap_rub: number;
  allow_auto_dunning: boolean;
  require_approval_on_taint_injection: boolean;
  require_54fz_receipt: boolean;
  tax_system_code: number;
  default_vat_code: number;
  default_customer_email: string;
}

export interface Tenant {
  id: string;
  name: string;
  shop_id: string;
  mode: 'live_mcp' | 'sandbox';
  preset: 'events_fz193' | 'ecommerce_14d' | 'saas_dunning';
  mcp_url: string;
  has_token: boolean;
  token_fingerprint: string;
  policy: TenantPolicy;
  created_at: string;
}

export interface ApprovalItem {
  id: string;
  tenant_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  approval_hash: string;
  idempotency_key: string;
  amount_rub: number;
  risk_level: string;
  summary: string;
  reasons: string[];
  injection_detected: boolean;
  status: 'PENDING' | 'APPROVED' | 'REJECTED' | 'EXECUTED' | 'FAILED';
  created_at: string;
  decided_at?: string | null;
  decided_by?: string | null;
  execution_result?: Record<string, unknown> | null;
}

export interface MCPLogEntry {
  id: string;
  tenant_id: string;
  created_at: string;
  mode: string;
  tool_name: string;
  request_args: Record<string, unknown>;
  response_ok: boolean;
  latency_ms: number;
  response_preview: Record<string, unknown>;
}

export interface AuditLedgerEntry {
  id: string;
  tenant_id: string;
  created_at: string;
  actor: string;
  action: string;
  tool_name?: string | null;
  policy_decision?: string | null;
  approval_hash?: string | null;
  details: Record<string, unknown>;
}

// Resolve API base: in standalone/Vite mode use relative URLs; inside Harnessly sandbox allow query param ?api=
function getApiBase(): string {
  const params = new URLSearchParams(window.location.search);
  const override = params.get('api');
  if (override) return override.replace(/\/$/, '');
  if (window.location.protocol === 'file:' || window.location.origin === 'null') {
    return 'http://127.0.0.1:8080';
  }
  return '';
}

export const API_BASE = getApiBase();

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const errText = await res.text();
    let msg = errText;
    try {
      const parsed = JSON.parse(errText);
      msg = parsed.detail || errText;
    } catch {
      // keep raw
    }
    throw new Error(msg || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => request<{ status: string; tenants: number; llm_configured: boolean; llm_model: string }>('/healthz'),
  listTenants: () => request<Tenant[]>('/api/tenants'),
  createTenant: (body: {
    name: string;
    shop_id: string;
    mode: 'live_mcp' | 'sandbox';
    preset: 'events_fz193' | 'ecommerce_14d' | 'saas_dunning';
    mcp_token: string;
    policy: Partial<TenantPolicy>;
  }) => request<Tenant>('/api/tenants', { method: 'POST', body: JSON.stringify(body) }),
  updatePolicy: (tenantId: string, policy: TenantPolicy) =>
    request<Tenant>(`/api/tenants/${tenantId}/policy`, { method: 'PATCH', body: JSON.stringify(policy) }),
  listMcpTools: (tenantId: string) =>
    request<{ count: number; tools: Array<{ name: string; description?: string }> }>(`/api/tenants/${tenantId}/mcp/tools`),
  processTicket: (body: {
    tenant_id: string;
    buyer_name: string;
    buyer_email: string;
    message: string;
    payment_id?: string;
    days_until_event?: number;
    days_since_purchase?: number;
  }) => request<Record<string, any>>('/api/tickets/process', { method: 'POST', body: JSON.stringify(body) }),
  listApprovals: (tenantId: string) => request<ApprovalItem[]>(`/api/approvals?tenant_id=${encodeURIComponent(tenantId)}`),
  decideApproval: (approvalId: string, approve: boolean, approvalHash: string) =>
    request<ApprovalItem>(`/api/approvals/${approvalId}/decide`, {
      method: 'POST',
      body: JSON.stringify({ approve, approval_hash: approvalHash, decided_by: 'owner' }),
    }),
  cfoAudit: (tenantId: string) => request<Record<string, any>>(`/api/cfo/audit/${encodeURIComponent(tenantId)}`),
  runAutopayment: (body: {
    tenant_id: string;
    payment_method_id: string;
    amount_rub: number;
    description: string;
    customer_email: string;
  }) => request<Record<string, any>>('/api/dunning/autopayment', { method: 'POST', body: JSON.stringify(body) }),
  createTestPayment: (body: {
    tenant_id: string;
    amount_rub: number;
    description: string;
    customer_email: string;
    save_payment_method: 'required' | 'optional' | 'none';
  }) => request<Record<string, any>>('/api/workbench/payment', { method: 'POST', body: JSON.stringify(body) }),
  createTestInvoice: (body: {
    tenant_id: string;
    amount_rub: number;
    description: string;
    customer_email: string;
    item_description: string;
  }) => request<Record<string, any>>('/api/workbench/invoice', { method: 'POST', body: JSON.stringify(body) }),
  listLedger: (tenantId: string) => request<AuditLedgerEntry[]>(`/api/ledger?tenant_id=${encodeURIComponent(tenantId)}`),
  listMcpLogs: (tenantId: string) => request<MCPLogEntry[]>(`/api/mcp/logs?tenant_id=${encodeURIComponent(tenantId)}`),
};
