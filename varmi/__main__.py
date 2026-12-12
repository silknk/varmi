"""Çalıştırma: python -m varmi"""
from __future__ import annotations

import logging
import os
import sys

from telegram import Update
from telegram.ext import ApplicationBuilder, PicklePersistence

from .ai import ClaudePartAI
from .ai_openai import OpenAIPartAI
from .bot import VarmiBot
from .budget import Budget, Prices
from .config import Settings
from .pricing import PriceRefs
from .store import Store


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()
    if problems := settings.validate():
        for p in problems:
            logging.error(p)
        sys.exit(1)

    store = Store(settings.db_path, seller_daily_cap=settings.seller_daily_cap,
                  request_ttl_hours=settings.request_ttl_hours)
    if settings.ai_provider == "openai":
        budget = Budget(store, settings.ai_budget_usd, Prices(*settings.openai_text_prices), settings.openai_model)
        ai = OpenAIPartAI(settings.openai_model, settings.openai_effort, budget=budget,
                          vision_model=settings.openai_vision_model)
        logging.info("Yapay zekâ bütçesi: %.3f $ / %.2f $ kullanıldı", store.ai_spent_usd(), settings.ai_budget_usd)
        model_name, key_name = settings.openai_model, "OPENAI_API_KEY"
    else:
        ai = ClaudePartAI(settings.model, settings.effort)
        model_name, key_name = settings.model, "ANTHROPIC_API_KEY"
    if not os.getenv(key_name):
        logging.warning("%s tanımlı değil: kayıt çalışır ama parça tanıma çalışmaz.", key_name)
    settings.state_path.parent.mkdir(parents=True, exist_ok=True)
    bot = VarmiBot(settings, store, ai, PriceRefs(settings.price_refs_csv))
    app = (ApplicationBuilder()
           .token(settings.telegram_token)
           .connect_timeout(20).read_timeout(30).write_timeout(30)
           .get_updates_connect_timeout(20).get_updates_read_timeout(40)
           .persistence(PicklePersistence(filepath=settings.state_path))
           .post_init(bot.post_init)
           .concurrent_updates(True)  # aynı anda gelen kullanıcılar birbirini beklemez
           .build())
    bot.register(app)
    logging.info("VarMı? başlıyor (yapay zekâ: %s / %s)", settings.ai_provider, model_name)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    main()
