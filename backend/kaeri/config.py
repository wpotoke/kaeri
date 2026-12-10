from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
Provider = Literal["nvidia", "openai", "anthropic", "gemini", "openrouter", "local"]
PROVIDERS: tuple[Provider, ...] = ("nvidia", "openai", "anthropic", "gemini", "openrouter", "local")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_url: SecretStr = SecretStr("postgresql+psycopg://kaeri:kaeri-local@127.0.0.1:5432/kaeri")
    llm_provider: Provider = "nvidia"
    nvidia_api_key: SecretStr = SecretStr("")
    nvidia_model: str = "z-ai/glm-5.3-flash"
    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = "gpt-4.1-mini"
    anthropic_api_key: SecretStr = SecretStr("")
    anthropic_model: str = "claude-haiku-4-5"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.1-flash-lite"
    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_model: str = "meta/muse-ember-1.1:free"
    openrouter_proxy_url: AnyHttpUrl | None = None
    local_model_url: AnyHttpUrl | None = None
    local_api_key: SecretStr = SecretStr("")
    local_model: str = "qwen3.5-0.8b"
    voice_enabled: bool = True
    voice_model_dir: Path = ROOT / ".models"
    voice_tts_provider: Literal["voicestudio", "supertonic"] = "voicestudio"
    voicestudio_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:3900")
    voicestudio_api_key: SecretStr = SecretStr("")
    voicestudio_tts_model: str = "omnivoice-gguf"
    voicestudio_voice: str = "default"
    voicestudio_num_steps: int | None = Field(default=None, ge=1, le=64)
    cookie_secure: bool = False

    def credentials(self, provider: Provider) -> tuple[str, str]:
        secret: SecretStr = getattr(self, f"{provider}_api_key")
        model: str = getattr(self, f"{provider}_model")
        return secret.get_secret_value().strip(), model.strip()

    def provider_configured(self, provider: Provider) -> bool:
        if provider == "local":
            return self.local_model_url is not None
        return bool(self.credentials(provider)[0])
