"""OpenAI ile parça tanıma: ClaudePartAI ile aynı arayüz, aynı istem ve şema."""
from __future__ import annotations

import base64
import json
import logging

import openai

from .ai import (IDENTIFY_SCHEMA, IDENTIFY_SYSTEM, MATCH_SCHEMA, MATCH_SYSTEM, AIError, identify_text,
                 match_prompt)
from .config import OPENAI_VISION_DEFAULT
from .models import PartQuery

log = logging.getLogger(__name__)


class OpenAIPartAI:
    def __init__(self, model: str, reasoning_effort: str = "low", client: openai.AsyncOpenAI | None = None,
                 budget=None, *, vision_model: str = OPENAI_VISION_DEFAULT):
        self.model = model
        self.vision_model = vision_model
        self.reasoning_effort = reasoning_effort
        self._client = client
        self.budget = budget  # varmi.budget.Budget: harcama sınırı ve kayıt

    @property
    def client(self) -> openai.AsyncOpenAI:
        if self._client is None:
            try:
                self._client = openai.AsyncOpenAI()
            except openai.OpenAIError as exc:
                log.error("OpenAI anahtarı yok: OPENAI_API_KEY tanımlayın.")
                raise AIError("Yapay zekâ henüz bağlanmadı.") from exc
        return self._client

    TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
    TRANSCRIBE_USD_PER_MIN = 0.003
    TRANSCRIBE_HINT = ("Oto sanayi, yedek parça talebi. Örnek kelimeler: EGR, baskı balata, debriyaj seti, "
                       "devirdaim, şarj dinamosu, alternatör, triger seti, enjektör, turbo, amortisör, salıncak, "
                       "rotil, z rotu, balata, disk, far, stop, ayna, tampon, Passat, Clio, Egea, Doblo, Linea.")

    async def transcribe(self, audio: bytes, *, seconds: int = 0, filename: str = "ses.ogg") -> str:
        """Sesli mesajı Türkçe yazıya çevirir."""
        if self.budget:
            self.budget.check()
        try:
            result = await self.client.audio.transcriptions.create(
                model=self.TRANSCRIBE_MODEL, file=(filename, audio), language="tr", prompt=self.TRANSCRIBE_HINT)
        except openai.AuthenticationError as exc:
            raise AIError("Yapay zekâ henüz bağlanmadı.") from exc
        except openai.RateLimitError as exc:
            raise AIError("Yoğunluk var, birazdan tekrar deneyin.") from exc
        except openai.APIConnectionError as exc:
            raise AIError("Yapay zekâ servisine bağlanılamadı.") from exc
        except openai.APIStatusError as exc:
            log.error("OpenAI ses hatası %s: %s", exc.status_code, exc.message)
            raise AIError("Sesli mesaj şu an çözülemedi.") from exc
        if self.budget:
            self.budget.record_cost(self.TRANSCRIBE_MODEL, max(seconds, 1) / 60 * self.TRANSCRIBE_USD_PER_MIN,
                                    purpose="ses")
        return (getattr(result, "text", "") or "").strip()

    async def _json_call(self, *, system: str, content: list[dict], schema: dict, name: str, model: str) -> dict:
        kwargs: dict = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": name, "schema": schema, "strict": True}},
            "max_completion_tokens": 8000,
        }
        if self.reasoning_effort and model.startswith(("gpt-5", "o1", "o3", "o4")):
            kwargs["reasoning_effort"] = self.reasoning_effort
        if self.budget:
            self.budget.check()
        try:
            response = await self.client.chat.completions.create(**kwargs)
        except openai.AuthenticationError as exc:
            log.error("OpenAI API anahtarı geçersiz.")
            raise AIError("Yapay zekâ henüz bağlanmadı.") from exc
        except openai.RateLimitError as exc:
            log.error("OpenAI kota/hız sınırı: %s", exc)
            raise AIError("Yoğunluk var, birazdan tekrar deneyin.") from exc
        except openai.APIConnectionError as exc:
            raise AIError("Yapay zekâ servisine bağlanılamadı.") from exc
        except openai.APIStatusError as exc:
            log.error("OpenAI API hatası %s: %s", exc.status_code, exc.message)
            raise AIError("Yapay zekâ servisi şu an cevap veremedi.") from exc

        usage = getattr(response, "usage", None)
        if self.budget and usage:
            details = getattr(usage, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", 0) or 0
            self.budget.record(usage.prompt_tokens or 0, usage.completion_tokens or 0, cached,
                               purpose=name, model=model)
        choice = response.choices[0]
        if getattr(choice.message, "refusal", None):
            raise AIError("Bu içerik işlenemedi.")
        if choice.finish_reason == "length":
            raise AIError("Cevap yarım kaldı, tekrar deneyin.")
        if not choice.message.content:
            raise AIError("Yapay zekâdan cevap alınamadı.")
        try:
            return json.loads(choice.message.content)
        except json.JSONDecodeError as exc:
            raise AIError("Yapay zekâ cevabı okunamadı.") from exc

    async def identify(self, *, image: bytes | None, media_type: str = "image/jpeg",
                       text: str | None = None, correction: str | None = None,
                       extra_images: list[tuple[bytes, str]] | None = None,
                       examples: list[str] | None = None) -> PartQuery:
        images = ([(image, media_type)] if image else []) + list(extra_images or [])
        if not images and not text:
            raise AIError("Fotoğraf ya da açıklama gerekli.")
        content: list[dict] = []
        for raw, mt in images:
            data = base64.standard_b64encode(raw).decode()
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:{mt};base64,{data}", "detail": "high"}})
        content.append({"type": "text", "text": identify_text(text, correction, examples)})
        data = await self._json_call(system=IDENTIFY_SYSTEM, content=content, schema=IDENTIFY_SCHEMA,
                                     name="parca", model=self.vision_model if images else self.model)
        return PartQuery.model_validate(data)

    async def match_candidates(self, query: PartQuery, candidates: dict[int, PartQuery]) -> dict[int, str]:
        if not candidates:
            return {}
        data = await self._json_call(system=MATCH_SYSTEM, content=[{"type": "text",
                                                                    "text": match_prompt(query, candidates)}],
                                     schema=MATCH_SCHEMA, name="eslesme", model=self.model)
        return {m["id"]: m["reason"] for m in data.get("matches", []) if m.get("id") in candidates}
