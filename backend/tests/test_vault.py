import pytest
from cryptography.exceptions import InvalidTag

from app.security.vault import TokenVault


def test_encrypt_decrypt_roundtrip() -> None:
    vault = TokenVault()
    ct = vault.encrypt("tenant-a", "super-secret-mcp-token-123")
    assert "super-secret" not in ct
    assert vault.decrypt("tenant-a", ct) == "super-secret-mcp-token-123"


def test_aad_prevents_cross_tenant_replay() -> None:
    vault = TokenVault()
    ct = vault.encrypt("tenant-a", "secret-token")
    with pytest.raises(InvalidTag):
        vault.decrypt("tenant-b", ct)


def test_fingerprint_does_not_leak_secret() -> None:
    token = "demo_mcp_token_example_xyz"
    fp = TokenVault.fingerprint(token)
    assert fp.startswith("sha256:")
    assert "Secret" not in fp
    assert len(fp) == 17
