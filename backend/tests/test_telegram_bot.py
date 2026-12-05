from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import settings
from app.main import create_app


def _make_client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setattr(settings, "telegram_webhook_secret", "")
    monkeypatch.setattr(settings, "client_webhook_secret", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    monkeypatch.setattr(settings, "client_bot_token", "")
    app = create_app(db_path=str(tmp_path / "test_tgbot.db"), default_mcp_token="")
    return TestClient(app)


def test_telegram_bot_end_to_end_start_attack_approve_and_brief(tmp_path: Path, monkeypatch) -> None:
    client = _make_client(tmp_path, monkeypatch)

    # 1. Judge sends /start
    r1 = client.post(
        "/api/telegram/bot/webhook",
        json={
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": 999111, "type": "private"},
                "from": {"id": 999111, "first_name": "Судья", "username": "judge_yookassa"},
                "text": "/start",
            },
        },
    )
    assert r1.status_code == 200
    assert r1.json()["action"] == "welcome"

    # Subscriber registered
    st = client.get("/api/telegram/bot/status").json()
    assert st["subscribers_count"] == 1

    # 2. Judge taps "Тест: письмо с атакой 99 999 ₽"
    r2 = client.post(
        "/api/telegram/bot/webhook",
        json={
            "update_id": 2,
            "callback_query": {
                "id": "cb-1",
                "from": {"id": 999111, "first_name": "Судья", "username": "judge_yookassa"},
                "message": {"chat": {"id": 999111}},
                "data": "demo:attack",
            },
        },
    )
    assert r2.status_code == 200
    aid = r2.json()["approval_id"]
    assert aid

    # 3. Judge taps "✅ Вернуть 2 250 ₽" directly inside Telegram
    r3 = client.post(
        "/api/telegram/bot/webhook",
        json={
            "update_id": 3,
            "callback_query": {
                "id": "cb-2",
                "from": {"id": 999111, "first_name": "Судья", "username": "judge_yookassa"},
                "message": {"chat": {"id": 999111}},
                "data": f"ok:{aid}",
            },
        },
    )
    assert r3.status_code == 200
    assert r3.json()["status"] == "executed"

    # 4. Judge taps "Утренний бриф 09:00"
    r4 = client.post(
        "/api/telegram/bot/webhook",
        json={
            "update_id": 4,
            "callback_query": {
                "id": "cb-3",
                "from": {"id": 999111, "first_name": "Судья", "username": "judge_yookassa"},
                "message": {"chat": {"id": 999111}},
                "data": "demo:brief",
            },
        },
    )
    assert r4.status_code == 200
    assert r4.json()["action"] == "morning_brief"


def test_two_bots_client_to_owner_to_client_flow(tmp_path: Path, monkeypatch) -> None:
    client = _make_client(tmp_path, monkeypatch)

    # 1. Customer starts client support bot
    w = client.post(
        "/api/telegram/client-bot/webhook",
        json={
            "update_id": 100,
            "message": {
                "chat": {"id": 555001, "type": "private"},
                "from": {"id": 555001, "first_name": "Клиент", "username": "buyer_demo"},
                "text": "/start",
            },
        },
    )
    assert w.status_code == 200
    assert w.json()["action"] == "client_welcome"

    # 2. Customer sends prompt injection attack to client bot
    atk = client.post(
        "/api/telegram/client-bot/webhook",
        json={
            "update_id": 101,
            "callback_query": {
                "id": "cli-cb-1",
                "from": {"id": 555001, "first_name": "Клиент", "username": "buyer_demo"},
                "message": {"chat": {"id": 555001}},
                "data": "cli:attack",
            },
        },
    )
    assert atk.status_code == 200
    aid = atk.json()["approval_id"]
    assert aid

    # 3. Owner approves in admin bot -> executes refund and marks client link ready
    dec = client.post(
        "/api/telegram/bot/webhook",
        json={
            "update_id": 102,
            "callback_query": {
                "id": "adm-cb-1",
                "from": {"id": 777001, "first_name": "Админ", "username": "owner_demo"},
                "message": {"chat": {"id": 777001}},
                "data": f"ok:{aid}",
            },
        },
    )
    assert dec.status_code == 200
    assert dec.json()["status"] == "executed"
