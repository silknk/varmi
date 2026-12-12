"""Yapay zekâ harcama koruması.

Her çağrının gerçek token kullanımı fiyatla çarpılıp veritabanına yazılır.
Toplam harcama AI_BUDGET_USD'ye ulaşınca yeni çağrı yapılmaz; bot çalışmaya
devam eder, yalnızca parça tanıma "bütçe doldu" der. Ayrıca OpenAI tarafında
anahtar için kesin aylık sınır ve otomatik yükleme kapalı olduğundan bakiye aşılamaz.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from .ai import AIError
from .config import openai_model_prices

log = logging.getLogger(__name__)


@dataclass
class Prices:
    """Milyon token başına ABD doları."""
    input: float
    cached_input: float
    output: float

    def cost(self, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> float:
        fresh = max(0, input_tokens - cached_tokens)
        return (fresh * self.input + cached_tokens * self.cached_input + output_tokens * self.output) / 1_000_000


class Budget:
    def __init__(self, store, limit_usd: float, prices: Prices, model: str):
        self.store, self.limit, self.prices, self.model = store, limit_usd, prices, model
        self._warned = False

    def spent(self) -> float:
        return self.store.ai_spent_usd()

    def check(self) -> None:
        if self.limit > 0 and self.spent() >= self.limit:
            log.error("Yapay zekâ bütçesi doldu: %.3f $ / %.2f $", self.spent(), self.limit)
            raise AIError("Yapay zekâ kullanım sınırı doldu; ekip bilgilendirildi.")

    def record_cost(self, model: str, cost_usd: float, purpose: str = "") -> None:
        """Token yerine süreye göre ücretlenen çağrılar (ses → yazı) için."""
        self.store.add_ai_usage(model=model, input_tokens=0, output_tokens=0, cached_tokens=0,
                                cost_usd=cost_usd, purpose=purpose)

    def record(self, input_tokens: int, output_tokens: int, cached_tokens: int = 0, purpose: str = "", *,
               model: str | None = None) -> float:
        model = model or self.model
        prices = self.prices if model == self.model else Prices(*openai_model_prices(model))
        cost = prices.cost(input_tokens, output_tokens, cached_tokens)
        self.store.add_ai_usage(model=model, input_tokens=input_tokens, output_tokens=output_tokens,
                                cached_tokens=cached_tokens, cost_usd=cost, purpose=purpose)
        spent = self.spent()
        if self.limit > 0 and not self._warned and spent >= 0.8 * self.limit:
            self._warned = True
            log.warning("Yapay zekâ bütçesinin %%80'i kullanıldı: %.3f $ / %.2f $", spent, self.limit)
        return cost
