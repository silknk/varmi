"""ai.py: Claude isteğinin biçimi ve hata yolları (ağa çıkmadan)."""
import json
from types import SimpleNamespace

import httpx
import anthropic
import pytest

from varmi.ai import FALLBACK_BETA, AIError, ClaudePartAI
from varmi.models import PartQuery


class FakeMessages:
    def __init__(self, response=None, exc=None):
        self.response, self.exc, self.kwargs = response, exc, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.exc:
            raise self.exc
        return self.response


def client_with(messages):
    return SimpleNamespace(beta=SimpleNamespace(messages=messages))


def reply(payload, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop,
                           content=[SimpleNamespace(type="thinking"),
                                    SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))])


PART = {"part_name": "EGR valfi", "category": "Motor", "vehicle_brand": "Volkswagen", "vehicle_model": "Passat",
        "vehicle_year": "2015", "engine": "1.6 TDI", "oem_codes": ["03L131501"], "confidence": "yüksek",
        "missing_info_question": "", "vehicle_chassis": "", "photo_kind": "tek_parca",
        "candidates": [], "warning_explanation": ""}


@pytest.mark.asyncio
async def test_identify_sends_image_schema_and_fallbacks():
    msgs = FakeMessages(reply(PART))
    ai = ClaudePartAI("claude-opus-5-5", "low", client=client_with(msgs))
    q = await ai.identify(image=b"\xff\xd8", text="passat egr")
    assert q.part_name == "EGR valfi" and q.category == "Motor"
    kw = msgs.kwargs
    assert kw["model"] == "claude-opus-5-5"
    assert kw["betas"] == [FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert kw["output_config"]["effort"] == "low"
    assert kw["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "thinking" not in kw
    content = kw["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["type"] == "base64"


@pytest.mark.asyncio
async def test_refusal_raises():
    ai = ClaudePartAI("m", client=client_with(FakeMessages(reply({}, stop="refusal"))))
    with pytest.raises(AIError):
        await ai.identify(image=None, text="x parça")


@pytest.mark.asyncio
async def test_api_errors_become_ai_error():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    exc = anthropic.APIConnectionError(request=req)
    ai = ClaudePartAI("m", client=client_with(FakeMessages(exc=exc)))
    with pytest.raises(AIError):
        await ai.identify(image=None, text="x parça")


@pytest.mark.asyncio
async def test_match_candidates_filters_unknown_ids():
    msgs = FakeMessages(reply({"matches": [{"id": 7, "reason": "aynı OEM"}, {"id": 999, "reason": "uydurma"}]}))
    ai = ClaudePartAI("m", client=client_with(msgs))
    cand = {7: PartQuery(part_name="EGR", vehicle_brand="Volkswagen")}
    out = await ai.match_candidates(PartQuery(**PART), cand)
    assert out == {7: "aynı OEM"}


@pytest.mark.asyncio
async def test_prompt_has_glossary_examples_and_all_images():
    msgs = FakeMessages(reply(PART))
    ai = ClaudePartAI("m", client=client_with(msgs))
    await ai.identify(image=b"a", text="baskı balata", extra_images=[(b"b", "image/png")],
                      examples=["örnek düzeltme"])
    assert "Debriyaj seti: baskı balata" in msgs.kwargs["system"]
    content = msgs.kwargs["messages"][0]["content"]
    assert [c["type"] for c in content] == ["image", "image", "text"]
    assert content[1]["source"]["media_type"] == "image/png"
    assert "örnek düzeltme" in content[2]["text"]
