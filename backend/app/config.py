from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment or .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    yookassa_mcp_url: str = "https://mcp.yookassa.ru/hackathon"
    yookassa_default_shop_id: str = "1548729"
    yookassa_default_mcp_token: str = ""

    payops_vault_master_key: str = ""

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "qwen-plus"
    llm_timeout_seconds: float = 20.0

    payops_db_path: str = "./payops.db"
    payops_host: str = "0.0.0.0"
    payops_port: int = 8080
    payops_public_url: str = "https://payops.harnessly.ru"

    telegram_bot_token: str = ""
    telegram_bot_username: str = ""
    telegram_webhook_secret: str = ""

    client_bot_token: str = ""
    client_bot_username: str = ""
    client_webhook_secret: str = ""


settings = Settings()
