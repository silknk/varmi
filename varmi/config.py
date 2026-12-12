"""Ortam değişkenlerinden okunan ayarlar."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

OPENAI_TEXT_DEFAULT = "gpt-5.4-mini"
OPENAI_VISION_DEFAULT = "gpt-5.4"
# Milyon token başına USD: girdi, önbellekten okunan girdi, çıktı.
OPENAI_MODEL_PRICES = {
    "gpt-5.4-mini": (0.75, 0.075, 4.5),
    "gpt-5.4": (2.5, 0.25, 15.0),
}


def openai_model_prices(model: str) -> tuple[float, float, float]:
    # Tarihli sürümler, model ailesinin fiyatını kullanır.
    for name, prices in OPENAI_MODEL_PRICES.items():
        if model == name or (model.startswith(name + "-") and model[len(name) + 1:len(name) + 5].isdigit()):
            return prices
    return OPENAI_MODEL_PRICES[OPENAI_VISION_DEFAULT]


def _price_override(variable: str) -> float | None:
    raw = os.getenv(variable, "").strip()
    return float(raw) if raw else None


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _ids(name: str) -> frozenset[int]:
    raw = os.getenv(name, "")
    return frozenset(int(x) for x in raw.replace(" ", "").split(",") if x)


@dataclass(frozen=True)
class Settings:
    telegram_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
    # Yapay zekâ sağlayıcısı: "openai" ya da "claude". Boşsa OPENAI_API_KEY varsa openai seçilir.
    ai_provider: str = field(default_factory=lambda: (os.getenv("AI_PROVIDER", "").strip().lower()
                                                      or ("openai" if os.getenv("OPENAI_API_KEY") else "claude")))
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL") or OPENAI_TEXT_DEFAULT)
    openai_vision_model: str = field(default_factory=lambda: os.getenv("OPENAI_VISION_MODEL") or OPENAI_VISION_DEFAULT)
    # Harcama koruması: toplam yapay zekâ harcaması bu tutara ulaşınca parça tanıma durur (0 = sınırsız).
    ai_budget_usd: float = field(default_factory=lambda: float(os.getenv("AI_BUDGET_USD", "8") or 0))
    # OPENAI_MODEL için isteğe bağlı fiyat geçersiz kılmaları.
    openai_price_in: float | None = field(default_factory=lambda: _price_override("OPENAI_PRICE_INPUT"))
    openai_price_cached: float | None = field(default_factory=lambda: _price_override("OPENAI_PRICE_CACHED"))
    openai_price_out: float | None = field(default_factory=lambda: _price_override("OPENAI_PRICE_OUTPUT"))
    # Tek kişinin bütçeyi tüketmesini önlemek için saatlik tanıma sınırı.
    user_hourly_ai_limit: int = field(default_factory=lambda: _int("USER_HOURLY_AI_LIMIT", 30))
    openai_effort: str = field(default_factory=lambda: os.getenv("OPENAI_REASONING_EFFORT", "low"))
    model: str = field(default_factory=lambda: os.getenv("VARMI_MODEL", "claude-opus-5-5"))
    effort: str = field(default_factory=lambda: os.getenv("VARMI_EFFORT", "low"))
    db_path: Path = field(default_factory=lambda: Path(os.getenv("DB_PATH", "data/varmi.db")))
    state_path: Path = field(default_factory=lambda: Path(os.getenv("STATE_PATH", "data/bot_state.pickle")))
    price_refs_csv: Path = field(default_factory=lambda: Path(os.getenv("PRICE_REFS_CSV", "data/price_refs.csv")))
    admin_ids: frozenset[int] = field(default_factory=lambda: _ids("ADMIN_IDS"))
    offer_window_minutes: int = field(default_factory=lambda: _int("OFFER_WINDOW_MINUTES", 15))
    followup_hours: int = field(default_factory=lambda: _int("FOLLOWUP_HOURS", 24))
    max_recipients: int = field(default_factory=lambda: _int("MAX_RECIPIENTS", 25))
    seller_daily_cap: int = field(default_factory=lambda: _int("SELLER_DAILY_CAP", 40))
    request_ttl_hours: int = field(default_factory=lambda: _int("REQUEST_TTL_HOURS", 48))

    @property
    def openai_text_prices(self) -> tuple[float, float, float]:
        input_price, cached_price, output_price = openai_model_prices(self.openai_model)
        return (input_price if self.openai_price_in is None else self.openai_price_in,
                cached_price if self.openai_price_cached is None else self.openai_price_cached,
                output_price if self.openai_price_out is None else self.openai_price_out)

    def validate(self) -> list[str]:
        problems = []
        if not self.telegram_token:
            problems.append("TELEGRAM_BOT_TOKEN tanımlı değil (.env dosyasına ekleyin).")
        if self.ai_provider not in {"openai", "claude"}:
            problems.append(f"AI_PROVIDER geçersiz: {self.ai_provider} (openai ya da claude olmalı)")
        if self.effort not in {"low", "medium", "high", "xhigh", "max"}:
            problems.append(f"VARMI_EFFORT geçersiz: {self.effort}")
        return problems
