"""ai_openai.py: OpenAI isteğinin biçimi ve hata yolları (ağa çıkmadan)."""
import json
from types import SimpleNamespace

import httpx
import openai
import pytest

from varmi.ai import AIError
from varmi.ai_openai import OpenAIPartAI
from varmi.budget import Budget, Prices
from varmi.config import Settings, openai_model_prices
from varmi.models import PHOTO_KINDS, PartQuery
from varmi.store import Store

PART = {"part_name": "EGR valfi", "category": "Motor", "vehicle_brand": "Volkswagen", "vehicle_model": "Passat",
        "vehicle_year": "2015", "engine": "1.6 TDI", "oem_codes": ["03L131501"], "confidence": "yüksek",
        "missing_info_question": "", "vehicle_chassis": "", "photo_kind": "tek_parca",
        "candidates": [], "warning_explanation": ""}


class FakeCompletions:
    def __init__(self, response=None, exc=None):
        self.response, self.exc, self.kwargs = response, exc, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.exc:
            raise self.exc
        return self.response


def client_with(comp):
    return SimpleNamespace(chat=SimpleNamespace(completions=comp))


def reply(payload=None, finish="stop", refusal=None):
    msg = SimpleNamespace(content=None if payload is None else json.dumps(payload, ensure_ascii=False),
                          refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])


@pytest.mark.asyncio
async def test_identify_sends_image_and_strict_schema():
    comp = FakeCompletions(reply(PART))
    ai = OpenAIPartAI("gpt-5-mini", "low", client=client_with(comp))
    q = await ai.identify(image=b"\xff\xd8", media_type="image/jpeg", text="passat egr")
    assert q.part_name == "EGR valfi" and q.oem_codes == ["03L131501"]
    kw = comp.kwargs
    assert kw["model"] == "gpt-5.4" and kw["reasoning_effort"] == "low"
    fmt = kw["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    schema = fmt["json_schema"]["schema"]
    assert schema["properties"]["photo_kind"]["enum"] == PHOTO_KINDS
    assert schema["properties"]["candidates"]["maxItems"] == 4
    assert {"candidates", "photo_kind", "vehicle_chassis", "warning_explanation"} <= set(schema["required"])
    user = kw["messages"][1]["content"]
    assert user[0]["type"] == "image_url" and user[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "passat egr" in user[1]["text"]


@pytest.mark.asyncio
async def test_non_reasoning_model_gets_no_effort():
    comp = FakeCompletions(reply(PART))
    await OpenAIPartAI("gpt-4o", "low", client=client_with(comp)).identify(image=None, text="egr")
    assert "reasoning_effort" not in comp.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("resp", [reply(refusal="no"), reply(PART, finish="length"), reply(None)])
async def test_bad_replies_raise(resp):
    with pytest.raises(AIError):
        await OpenAIPartAI("gpt-5-mini", client=client_with(FakeCompletions(resp))).identify(image=None, text="x")


@pytest.mark.asyncio
async def test_api_error_becomes_ai_error():
    exc = openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
    with pytest.raises(AIError):
        await OpenAIPartAI("gpt-5-mini", client=client_with(FakeCompletions(exc=exc))).identify(image=None, text="x")


@pytest.mark.asyncio
async def test_missing_key_becomes_ai_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(AIError):
        await OpenAIPartAI("gpt-5-mini").identify(image=None, text="x")


@pytest.mark.asyncio
async def test_match_candidates():
    comp = FakeCompletions(reply({"matches": [{"id": 3, "reason": "aynı parça"}, {"id": 42, "reason": "?"}]}))
    out = await OpenAIPartAI("gpt-5-mini", client=client_with(comp)).match_candidates(
        PartQuery(**PART), {3: PartQuery(part_name="EGR", vehicle_brand="Volkswagen")})
    assert out == {3: "aynı parça"}


def test_provider_auto_selection(monkeypatch):
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert Settings().ai_provider == "openai"
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert Settings().ai_provider == "claude"
    monkeypatch.setenv("AI_PROVIDER", "OpenAI")
    assert Settings().ai_provider == "openai"


def usage_reply(payload, pin, pout, cached=0):
    r = reply(payload)
    r.usage = SimpleNamespace(prompt_tokens=pin, completion_tokens=pout,
                              prompt_tokens_details=SimpleNamespace(cached_tokens=cached))
    return r


@pytest.mark.asyncio
async def test_budget_records_cost_and_blocks_when_full():
    store = Store(":memory:")
    budget = Budget(store, 0.0035, Prices(0.75, 0.075, 4.5), "gpt-5.4-mini")
    comp = FakeCompletions(usage_reply(PART, 2000, 100))
    ai = OpenAIPartAI("gpt-5.4-mini", client=client_with(comp), budget=budget)
    await ai.identify(image=None, text="egr")
    assert store.ai_spent_usd() == pytest.approx((2000 * 0.75 + 100 * 4.5) / 1e6)  # 0.00195 $
    await ai.identify(image=None, text="egr")          # 0.00195 < 0.0035: izin var, toplam 0.0039 olur
    with pytest.raises(AIError, match="sınırı doldu"):
        await ai.identify(image=None, text="egr")      # artık çağrı yapılmaz
    assert store.stats()["ai_cagri"] == 2


def test_cached_tokens_are_cheaper():
    p = Prices(0.75, 0.075, 4.5)
    assert p.cost(2000, 0, cached_tokens=1000) == pytest.approx((1000 * 0.75 + 1000 * 0.075) / 1e6)


def test_default_models_and_configurable_vision_model(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_VISION_MODEL", raising=False)
    settings = Settings()
    assert (settings.openai_model, settings.openai_vision_model) == ("gpt-5.4-mini", "gpt-5.4")
    monkeypatch.setenv("OPENAI_VISION_MODEL", "gpt-5.4-2026-03-05")
    assert Settings().openai_vision_model == "gpt-5.4-2026-03-05"
    assert openai_model_prices(Settings().openai_vision_model) == (2.5, 0.25, 15.0)
    assert openai_model_prices("baska-model") == (2.5, 0.25, 15.0)


async def test_budget_uses_text_and_vision_tariffs_including_extra_photos_and_cached_tokens():
    store = Store(":memory:")
    comp = FakeCompletions(usage_reply(PART, 2000, 100, cached=1000))
    text_model, vision_model = "gpt-5.4-mini", "gpt-5.4-2026-03-05"
    budget = Budget(store, 0, Prices(*openai_model_prices(text_model)), text_model)
    ai = OpenAIPartAI(text_model, client=client_with(comp), budget=budget, vision_model=vision_model)

    await ai.identify(image=None, text="passat egr")
    assert comp.kwargs["model"] == text_model
    await ai.identify(image=None, extra_images=[(b"etiket", "image/png")])
    assert comp.kwargs["model"] == vision_model
    assert comp.kwargs["messages"][1]["content"][0]["type"] == "image_url"
    comp.response = usage_reply({"matches": []}, 2000, 100, cached=1000)
    await ai.match_candidates(PartQuery(**PART), {1: PartQuery(**PART)})
    assert comp.kwargs["model"] == text_model

    rows = store.db.execute("SELECT model, purpose, cost_usd FROM ai_usage ORDER BY id").fetchall()
    assert [(row["model"], row["purpose"]) for row in rows] == [
        (text_model, "parca"), (vision_model, "parca"), (text_model, "eslesme"),
    ]
    text_cost = (1000 * 0.75 + 1000 * 0.075 + 100 * 4.5) / 1e6
    vision_cost = (1000 * 2.5 + 1000 * 0.25 + 100 * 15) / 1e6
    assert [row["cost_usd"] for row in rows] == pytest.approx([text_cost, vision_cost, text_cost])
    assert store.ai_spent_usd() == pytest.approx(2 * text_cost + vision_cost)
