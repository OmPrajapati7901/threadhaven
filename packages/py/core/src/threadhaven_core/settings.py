"""Runtime settings loaded from THREADHAVEN_* environment variables."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings. Later cards add fields; never read os.environ directly."""

    model_config = SettingsConfigDict(env_prefix="THREADHAVEN_", extra="ignore")
    data_dir: Path = Path(".data")
    kb_dir: Path = Path(".data/kb")
    log_level: str = "INFO"
    otlp_endpoint: str | None = None
