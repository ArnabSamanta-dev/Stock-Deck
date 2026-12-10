"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime settings for promptwaves."""

    gemini_api_key: str = ""
    gemini_model_fast: str = ""
    gemini_model_strong: str = ""
    gemini_rpm: int = 8
    gemini_max_concurrency: int = 2
    gemini_fallback_models: str = ""
    llm_strong_call_budget: int = 40
    llm_fast_call_budget: int = 250
    llm_timeout_fast: int = 20
    llm_timeout_strong: int = 40
    stage_deadline_screen: int = 60
    stage_deadline_verify: int = 60
    item_deadline_seconds: int = 25
    debater_model_role: str = "fast"
    debater_timeout: int = 20
    judge_timeout: int = 30
    # Default w_judge=0.75 / w_quant=0.25: quant heuristic showed no predictive edge over 0.50 in overlapping backtest
    forecast_w_judge: float = 0.75
    forecast_w_quant: float = 0.25
    analysis_stage_deadline: int = 45
    analysis_deadline: int = 120
    llm_daily_budgets: str = ""
    verify_with_search: bool = False
    app_env: str = "development"
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def require_gemini_api_key(self) -> str:
        """Return the Gemini API key or fail clearly if it is not configured."""
        key = self.gemini_api_key.strip()
        if not key:
            raise RuntimeError(
                "GEMINI_API_KEY is missing. Set GEMINI_API_KEY in .env or your "
                "environment before running model calls."
            )
        return key

    def fallback_model_list(self) -> list[str]:
        """Parse comma-separated GEMINI_FALLBACK_MODELS into an ordered list."""
        return [
            m.strip()
            for m in self.gemini_fallback_models.split(",")
            if m.strip()
        ]

    def daily_budget_map(self) -> dict[str, int]:
        """Parse comma-separated LLM_DAILY_BUDGETS (model=number); 0 means unknown/no soft limit."""
        budgets: dict[str, int] = {}
        for part in self.llm_daily_budgets.split(","):
            item = part.strip()
            if "=" not in item:
                continue
            model_name, raw_val = item.split("=", 1)
            m = model_name.strip()
            try:
                val = int(raw_val.strip())
            except ValueError:
                continue
            if m and val > 0:
                budgets[m] = val
        return budgets


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
