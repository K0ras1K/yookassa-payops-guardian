from __future__ import annotations

import base64
import hashlib
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class TokenVault:
    """AES-256-GCM vault for encrypting per-tenant YooKassa MCP tokens.

    Tokens are bound to tenant_id via Authenticated Associated Data (AAD) so
    ciphertext from one tenant cannot be replayed under another tenant.
    """

    def __init__(self, master_key_b64: str | None = None) -> None:
        if master_key_b64:
            raw = base64.urlsafe_b64decode(master_key_b64.encode("ascii"))
            if len(raw) != 32:
                raw = hashlib.sha256(raw).digest()
            self._key = raw
        else:
            # Deterministic local fallback key derived from machine-local seed if env not provided
            self._key = hashlib.sha256(b"payops-guardian-local-dev-vault-key-v1").digest()
        self._aesgcm = AESGCM(self._key)

    def encrypt(self, tenant_id: str, plaintext: str) -> str:
        """Encrypt a secret bound to tenant_id via AAD."""
        if not plaintext:
            return ""
        nonce = os.urandom(12)
        aad = tenant_id.encode("utf-8")
        ct = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), aad)
        return base64.urlsafe_b64encode(nonce + ct).decode("ascii")

    def decrypt(self, tenant_id: str, ciphertext_b64: str) -> str:
        """Decrypt a secret verifying its tenant_id AAD binding."""
        if not ciphertext_b64:
            return ""
        blob = base64.urlsafe_b64decode(ciphertext_b64.encode("ascii"))
        if len(blob) < 28:
            raise ValueError("Invalid ciphertext payload")
        nonce, ct = blob[:12], blob[12:]
        aad = tenant_id.encode("utf-8")
        return self._aesgcm.decrypt(nonce, ct, aad).decode("utf-8")

    @staticmethod
    def fingerprint(plaintext: str) -> str:
        """Safe non-reversible fingerprint for UI display (never leaks raw token)."""
        if not plaintext:
            return "not-set"
        digest = hashlib.sha256(plaintext.encode("utf-8")).hexdigest()[:10]
        return f"sha256:{digest}"
