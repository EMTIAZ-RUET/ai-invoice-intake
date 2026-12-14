"""All configuration in one place, read once from the environment (see .env.example).

Nothing else in the package reads environment variables for behaviour: the core logic receives
plain values, and the adapters and the app get them from `get_settings()`. Tests build their own
`Settings(...)` instead of patching globals.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DEFAULT_MODELS = ("deepseek/deepseek-v4.1-flash", "zhipu/glm-5.3-flash", "minimax/minimax-m3")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _number(name: str, default: float, problems: list[str]) -> float:
    raw = _env(name, str(default))
    try:
        return float(raw)
    except ValueError:
        problems.append(f"{name}={raw!r} is not a number.")
        return default


@dataclass(frozen=True)
class Settings:
    # --- reading (AI) -------------------------------------------------------------------------------
    models: tuple[str, ...] = DEFAULT_MODELS  # first two read in parallel; the third breaks ties
    consensus_policy: str = "majority"         # "majority" | "strict"
    # Below this, small print is unreliable for every model tested, and models can agree on the same
    # misreading. Set between what worked (~108 dpi sample 07) and what failed (~70 dpi).
    min_scan_dpi: float = 90.0
    llm_base_url: str = ""                     # any OpenAI-compatible API, e.g. https://openrouter.ai/api/v1
    llm_max_concurrency: int = 2
    llm_timeout_s: float = 180.0
    llm_max_attempts: int = 6
    has_llm_key: bool = False                  # the key itself stays in the environment, never in this object

    # --- registering --------------------------------------------------------------------------------
    auto_register: bool = True
    accounting_api_url: str = "http://localhost:8080"
    accounting_api_key: str = "demo-key-1234"

    # --- running ------------------------------------------------------------------------------------
    workers: int = 2
    data_dir: Path = Path("data")
    inbox_dir: Path = Path("invoices")
    action_token: str = ""                     # reviewer password for actions that spend money or write
    log_level: str = "INFO"

    problems: tuple[str, ...] = field(default=(), compare=False)

    @classmethod
    def from_env(cls) -> Settings:
        found: list[str] = []
        models = tuple(m.strip() for m in _env("EXTRACTION_MODELS", ",".join(DEFAULT_MODELS)).split(",") if m.strip())
        auto = _env("AUTO_REGISTER", "true").lower()
        policy = _env("CONSENSUS_POLICY", "majority").lower()
        has_key = bool(os.environ.get("LLM_API_KEY"))
        base_url = _env("LLM_BASE_URL", "").rstrip("/")
        if not has_key:
            found.append("LLM_API_KEY is not set: the AI cannot read invoices. Add it to the .env file.")
        if not base_url:
            found.append("LLM_BASE_URL is not set: add the address of your AI provider "
                         "(any OpenAI-compatible API) to the .env file.")
        if len(models) < 2:
            found.append("EXTRACTION_MODELS has fewer than 2 models: every invoice will need a person, "
                         "because nothing can confirm a single reading.")
        if auto not in ("true", "false"):
            found.append("AUTO_REGISTER must be true or false.")
        if policy not in ("majority", "strict"):
            found.append("CONSENSUS_POLICY must be majority or strict.")
        return cls(
            models=models,
            consensus_policy=policy if policy in ("majority", "strict") else "majority",
            min_scan_dpi=_number("MIN_SCAN_DPI", 90.0, found),
            llm_base_url=base_url,
            llm_max_concurrency=max(1, int(_number("LLM_MAX_CONCURRENCY", 2, found))),
            llm_timeout_s=_number("LLM_TIMEOUT_S", 180.0, found),
            llm_max_attempts=max(1, int(_number("LLM_MAX_ATTEMPTS", 6, found))),
            has_llm_key=has_key,
            auto_register=auto != "false",
            accounting_api_url=_env("ACCOUNTING_API_URL", "http://localhost:8080").rstrip("/"),
            accounting_api_key=_env("ACCOUNTING_API_KEY", "demo-key-1234"),
            workers=max(1, int(_number("WORKERS", 2, found))),
            data_dir=Path(_env("DATA_DIR", "data")),
            inbox_dir=Path(_env("INBOX_DIR", "invoices")),
            action_token=os.environ.get("ACTION_TOKEN", ""),
            log_level=_env("LOG_LEVEL", "INFO").upper(),
            problems=tuple(found),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """The process-wide settings, read once."""
    return Settings.from_env()
