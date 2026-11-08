"""Runtime settings loaded from THREADHAVEN_* environment variables (and, in the app, `.env`)."""

from pathlib import Path
from typing import Final, Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Read by the app's entry points only, so tests never pick up a developer's file. Real environment
# variables win over the file.
ENV_FILE: Final = Path(".env")


class Settings(BaseSettings):
    """Runtime settings. Later cards add fields; never read os.environ directly."""

    model_config = SettingsConfigDict(env_prefix="THREADHAVEN_", extra="ignore")
    data_dir: Path = Path(".data")
    kb_dir: Path = Path(".data/kb")
    log_level: str = "INFO"
    otlp_endpoint: str | None = None
    model_provider: Literal["openai_compat", "anthropic", "fake"] = "openai_compat"
    model_base_url: str = "http://localhost:11434/v1"  # Ollama; OmniRoute: :20128/v1
    model_name: str = ""  # must be pinned, never "auto"
    model_data_boundary: Literal["local", "plan", "free-tier", "paid-api"] = "local"
    model_key_ref: str | None = None  # "service/username" in the macOS Keychain
    # Development fallback when model_key_ref is unset, e.g. from a git-ignored .env file.
    # The Keychain ref wins; the value is masked in repr and never logged.
    model_api_key: SecretStr | None = None
    fake_script: Path | None = None  # used when model_provider == "fake"
    fake_delay_s: float = 0.0
    cookie_secure: bool = False
    session_days: int = 7
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "[::1]", "test"]
    lease_seconds: int = 30  # a run's lease lasts this long without a heartbeat
    heartbeat_seconds: int = 5  # the supervisor extends each lease this often
    # LangGraph's checkpointer file (ADR-0005); None means data_dir / "graph.sqlite".
    graph_db_path: Path | None = None
    trace_backends: tuple[Literal["langfuse"], ...] = ()
    langfuse_public_key_ref: str | None = None  # "service/username" in the Keychain
    langfuse_secret_key_ref: str | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"

    def graph_db(self) -> Path:
        """The file LangGraph's checkpointer uses, apart from the app database (ADR-0005)."""
        return self.graph_db_path or self.data_dir / "graph.sqlite"
