from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AP_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./var/agentplatform.db"
    data_dir: Path = Path("./var")

    owner_token: str = ""
    platform_secret: str = ""

    llm_provider: str = "offline"  # offline | openai | anthropic
    llm_model: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_timeout_s: float = 120.0

    search_backend: str = "wikipedia"  # wikipedia (no key) | brave (whole web, AP_SEARCH_API_KEY)
    search_lang: str = "fr"
    search_api_key: str = ""
    search_results_per_question: int = 3
    embedded_worker: bool = False

    approval_token_ttl_hours: int = 24
    question_timeout_hours: int = 24
    retry_base_s: float = 30.0
    retry_cap_s: float = 900.0
    max_rework_cycles: int = 2
    circuit_breaker_failures: int = 5
    circuit_breaker_pause_s: int = 600
    loop_message_threshold: int = 60

    sandbox_timeout_s: int = 30
    sandbox_memory_mb: int = 512
    egress_timeout_s: float = 20.0
    egress_max_bytes: int = 5 * 1024 * 1024
    egress_allow_private: bool = False
    search_url: str = ""
    sandbox_allow_unisolated: bool = False
    worker_poll_s: float = 1.0

    @property
    def artifact_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def outbox_dir(self) -> Path:
        return self.data_dir / "outbox"


@lru_cache
def get_settings() -> Settings:
    return Settings()
