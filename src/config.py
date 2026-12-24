"""
Settings loaded from .env via pydantic-settings.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    webhook_host: str = "0.0.0.0"
    webhook_port: int = 88
    webhook_public_url: str = "https://3.79.24.73:88"
    ssl_cert_path: str = "certs/webhook.pem"
    ssl_key_path: str = "certs/webhook.key"

    renders_dir: str = "data/renders"
    gallery_dir: str = "data/gallery"
    gallery_photo_max_bytes: int = 8 * 1024 * 1024  # 8 MB

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "shermos_bot"
    postgres_user: str = "shermos"
    postgres_password: str = "change_me"

    redis_url: str = "redis://localhost:6379/0"

    gemini_model: str = "gemini-3-flash-preview"
    llm_cli_command: str = "gemini"
    llm_cli_flags: str = "-p"
    max_llm_concurrency: int = 2
    # 180s gives Gemini enough headroom for the long-context calls we see in
    # chats with 80+ messages + memory summary. The previous 90s ceiling was
    # already being grazed (multiple ~46s observations) and pushed a real
    # client into the timeout path on 2026-05-10 with an open-ended "помоги
    # выбрать" voice message.
    llm_timeout_seconds: int = 180

    timezone: str = "Asia/Bishkek"

    bot_language: str = "ru"
    send_typing_indicator: bool = True
    # The model reads the whole dialogue. Only what does not fit here is shortened to a summary.
    dialogue_window_chars: int = 24000
    # People often send one thought in several messages. Wait for the rest and answer once.
    message_pause_seconds: float = 4
    render_cache_ttl_seconds: int = 3600
    # Hard ceiling for the 3D-render subprocess. Default 300s covers the
    # heaviest П-shape niche (3 walls × multi-section) on cold-start;
    # tunable via RENDER_TIMEOUT_SECONDS without a redeploy.
    render_timeout_seconds: int = 300
    # If a render exceeds this, we send the user an interim "working on it"
    # message so the chat does not feel stuck. Set to 0 to disable.
    render_progress_notify_after_seconds: int = 30

    mini_app_url: str = ""
    cms_admin_token: str = ""

    jwt_secret: str = "change_me_in_production"
    jwt_issuer: str = "shermos-api"
    jwt_ttl_days: int = 7
    jwt_refresh_ttl_days: int = 30

    otp_expiry_minutes: int = 10
    otp_max_attempts: int = 5
    otp_rate_limit_1h: int = 10

    cors_allowed_origins: str = ""  # comma-separated; empty = no CORS allowed

    # The second model: it answers while the limit of agy is spent. Empty command: there is only agy.
    codex_command: str = ""
    codex_sign_in: str = "/run/codex/auth.json"
    codex_model: str = "gpt-6.2-sol"
    codex_level: str = "low"
    codex_project_model: str = "gpt-6.2-sol"

    inference_url: str = ""
    # The model for design projects has a container of its own. Empty: the masters have no project mode.
    project_inference_url: str = ""
    projects_dir: str = "data/projects"
    waha_url: str = ""
    waha_api_key: str = ""
    waha_phone: str = ""
    waha_audience: str = ""  # comma-separated pilot phones, or * for all
    waha_send_images: bool = False
    # Shared with the computer that renders realistic pictures. Empty: no such pictures.
    photo_worker_token: str = ""
    owner_numbers: str = ""
    manual_confirmation: bool = False
    bridge_shared_secret: str = ""
    whatsapp_bridge_url: str = "http://localhost:3001"
    manager_whatsapp_bridge_url: str = ""
    manager_whatsapp_numbers: str = ""

    assemblyai_api_key: str = ""
    transcription_language: str = "ru"
    transcription_timeout_seconds: int = 60

    gemini_health_check_seconds: int = 1800
    memory_summary_max_chars: int = 3000

    log_level: str = "INFO"
    log_format: str = "json"

    @property
    def cors_allowed_origins_list(self) -> list[str]:
        if not self.cors_allowed_origins:
            return []
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]

    @property
    def manager_whatsapp_numbers_list(self) -> list[str]:
        if not self.manager_whatsapp_numbers:
            return []
        return [
            "".join(ch for ch in x if ch.isdigit())
            for x in self.manager_whatsapp_numbers.split(",")
            if "".join(ch for ch in x if ch.isdigit())
        ]

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
