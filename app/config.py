"""Central configuration. Everything is overridable through environment variables (see .env.example)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Tiny .env loader so we do not need python-dotenv."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip() if not line.strip().startswith("#") else ""
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


class Settings:
    # AI provider: "anthropic" (Claude - the production design) or "groq" (free tier, open-weight models
    # through an OpenAI-compatible API; see app/groq_adapter.py and docs/03-model-selection.md).
    llm_provider: str = _env("LLM_PROVIDER", "anthropic").lower()
    anthropic_api_key: str = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    groq_api_key: str = os.environ.get("GROQ_API_KEY", "").strip()
    groq_base_url: str = _env("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    # Free tier is ~8k tokens/min per model. If every model is rate-limited, wait this long at most and retry once.
    groq_max_wait_seconds: float = float(_env("GROQ_MAX_WAIT_SECONDS", "25"))

    # AI models (each provider has its own variables, so switching provider never mixes model IDs)
    if llm_provider == "groq":
        agent_model: str = _env("GROQ_AGENT_MODEL", "openai/gpt-oss-120b")
        agent_fallback_model: str = _env("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b")
        fast_model: str = _env("GROQ_FAST_MODEL", "openai/gpt-oss-20b")
        judge_model: str = _env("GROQ_JUDGE_MODEL", "qwen/qwen3.8-27b")
    else:
        agent_model: str = _env("AGENT_MODEL", "claude-opus-5-5")
        agent_fallback_model: str = _env("AGENT_FALLBACK_MODEL", "claude-sonnet-5-5")
        fast_model: str = _env("FAST_MODEL", "claude-haiku-5-5")
        judge_model: str = _env("JUDGE_MODEL", "claude-sonnet-5-5")
    # Open-weight models skip tool calls at low reasoning effort, so Groq defaults to medium.
    agent_effort: str = _env("AGENT_EFFORT", "medium" if llm_provider == "groq" else "low")
    llm_timeout_seconds: float = float(_env("LLM_TIMEOUT_SECONDS", "45"))
    # Spend cap for public demos: once live LLM spend for the local day reaches this, the app answers in degraded
    # mode until midnight. 0 = no cap (local runs, evals and benchmarks).
    daily_llm_budget_usd: float = float(_env("DAILY_LLM_BUDGET_USD", "0"))

    # Storage / paths
    db_path: Path = ROOT / _env("DB_PATH", "arka.db")
    data_dir: Path = ROOT / "data"
    reports_dir: Path = ROOT / "reports"
    catalog_path: Path = ROOT / "data" / "catalog.json"
    kb_dir: Path = ROOT / "data" / "kb"
    scoring_model_path: Path = ROOT / "data" / "scoring_model.json"

    # Time & compliance
    tz_offset_minutes: int = int(_env("TIMEZONE_OFFSET_MINUTES", "330"))
    quiet_hours_start: int = int(_env("QUIET_HOURS_START", "21"))
    quiet_hours_end: int = int(_env("QUIET_HOURS_END", "9"))
    max_followup_attempts: int = int(_env("MAX_FOLLOWUP_ATTEMPTS", "5"))

    # Automation
    daily_report_hour: int = int(_env("DAILY_REPORT_HOUR", "19"))
    scheduler_interval_seconds: int = int(_env("SCHEDULER_INTERVAL_SECONDS", "30"))
    scheduler_enabled: bool = _env("SCHEDULER_ENABLED", "1") == "1"
    management_emails: list[str] = [e.strip() for e in _env(
        "MANAGEMENT_EMAILS", "sales-head@arka.example").split(",") if e.strip()]
    admin_token: str = _env("ADMIN_TOKEN", "demo-admin")

    # Optional real delivery
    slack_webhook_url: str = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    smtp_host: str = os.environ.get("SMTP_HOST", "").strip()
    smtp_port: int = int(_env("SMTP_PORT", "587"))
    smtp_user: str = os.environ.get("SMTP_USER", "").strip()
    smtp_password: str = os.environ.get("SMTP_PASSWORD", "").strip()

    prompt_version: str = "sales-agent-v5"

    @property
    def llm_enabled(self) -> bool:
        return bool(self.groq_api_key if self.llm_provider == "groq" else self.anthropic_api_key)

    @property
    def agent_models(self) -> list[str]:
        """Model chain for agent turns. On Groq's free tier each model has its own tokens-per-minute budget, so the
        fast model joins the chain: a busy turn moves to the next model instead of to degraded mode. It goes second,
        because the free tier rejects any request over 7,000 tokens for qwen, which longer conversations exceed."""
        chain = [self.agent_model, self.agent_fallback_model]
        if self.llm_provider == "groq":
            chain.insert(1, self.fast_model)
        return list(dict.fromkeys(chain))

    @property
    def api_key_name(self) -> str:
        return "GROQ_API_KEY" if self.llm_provider == "groq" else "ANTHROPIC_API_KEY"


settings = Settings()

# USD per million tokens. Cache reads/writes priced separately (see docs/03-model-selection.md).
# Models not listed (e.g. Groq free tier) are logged at $0.
MODEL_PRICING = {
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_read": 0.20, "cache_write": 5.00},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
}
USD_TO_INR = 85.0
