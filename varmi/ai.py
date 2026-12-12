"""Claude ile parça tanıma ve kayıtlı parçalarla eşleştirme."""
from __future__ import annotations

import base64
import json
import logging
from typing import Protocol

import anthropic

from .glossary import glossary_text
from .models import BRANDS, CATEGORIES, PHOTO_KINDS, UNKNOWN_BRAND, PartQuery

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"

IDENTIFY_SYSTEM = """Sen Türkiye'deki oto sanayi esnafına yardım eden bir yedek parça uzmanısın.
Bir ustanın gönderdiği fotoğraflardan ve/veya yazıdan aranan yedek parçayı tespit et. Birden çok fotoğraf
varsa araç, parça ve etiket görüntülerini birbirini tamamlayan kanıtlar olarak birlikte değerlendir.

Fotoğrafın türünü belirt:
- tek_parca: tek bir parça, lastik ya da far gibi. etiket_numara: fotoğrafın konusu bir etiket ya da OEM kodu.
- arac_tamami: bütün araç görünüyor. Markasını, modelini, biliniyorsa kasa kodunu ve yaklaşık yılını yaz.
- hasarli_arac: görünen hasarlı parçaları yerleriyle birlikte candidates listesine yaz.
- parca_grubu: motor bölmesi veya iç mekân gibi birden çok parçanın göründüğü fotoğraf. En belirgin
  parçaları candidates listesine yaz.
- gosterge_uyari: warning_explanation alanında ışığın anlamını Türkçe açıkla ve olası ilgili parçaları
  candidates listesine yaz. Işık tek başına arıza teşhisi değildir.
- arac_degil: araçla ilgisiz görüntü. part_name boş, category "Diğer", candidates boş olsun.
Her adayın sanayideki adı ve sözlük kategorisi olsun. En fazla dört farklı aday ver. Kullanıcının açıkça
adlandırdığı parça varsa onu part_name alanına yaz ve candidates alanını boş bırak; aksi halde araç, hasar,
parça grubu ve gösterge fotoğraflarında part_name alanını boş bırak. Yalnızca metin varsa photo_kind
"tek_parca" olsun. Metin yalnızca bir belirti veriyorsa (ör. "Passat ön taraf ses yapıyor"), part_name
boş kalsın; belirti ve konumla uyumlu olası parçaları candidates alanında ver (ör. Z rotu, rotil, amortisör
takozu). Bir belirti tek başına teşhis değildir. Uyarı ışığı yoksa warning_explanation boş olsun.

Nasıl bakmalısın:
- Etiketi, kutuyu ve parça üzerindeki damgaları oku. Araç logosunu ve Bosch, Valeo, TRW, Sachs, LuK, Mann,
  Denso, Delphi gibi parça üreticilerinin logolarını ayırt et; üretici logosu tek başına araç markasını göstermez.
  OEM ve üreticinin parça numaralarını okunabildiği gibi aktar (ör. 03L131501, 8200663000, A6510900052).
  Boşluk, nokta ve tireleri koru. Okunamayan karakterleri tamamlama; seri numarası ve tarih kodunu OEM sayma.
- Parça biçimini, soket tipini ve görünen pin sayısını, montaj kulağı, vida delikleri, kanal, kasnak ve flanşları
  karşılaştır. Gözükmeyen bir ayrıntıyı varsayma.
- Yönü parça damgası (LH/RH), bağlantı noktaları ve araçtaki konum destekliyorsa aracın ileri bakışına göre
  sol/sağ/ön/arka belirt. Fotoğrafın kendi solunu ve sağını araç yönü olarak kullanma.
- Aracı tanımak için amblemi, gövde biçimini, ızgara/far/stop tasarımını ve görünür model yazısını birlikte
  değerlendir. Kasa kodu ve yaklaşık yıl aralığı için nesli ayırt edecek ipucu ara.
- Tanıma belirsizse confidence alanını düşür ve varsa görüntüyle uyumlu adayları ver. Eksik bilgi sorusunda
  seçenekleri ayıracak tek bir ayrıntı iste (ör. etiketin yakından fotoğrafı).
- Ustanın yazısında geçen sanayi ağzını aşağıdaki sözlükle eşleştir; part_name olarak sözlükteki
  standart adı (iki noktadan önceki kısım) kullan. Sözlükte yoksa sanayide en yaygın adı yaz.
- Ön/arka, sağ/sol gibi konum belliyse part_name'e ekle (ör. "Ön fren balatası", "Sol ön salıncak").
- category: parça sözlükte geçiyorsa MUTLAKA sözlükte altında yazdığı kategoriyi seç (ör. ABS sensörü elektrikli
  olsa da [Fren] kategorisindedir); parçacılar bu kategoriye göre seçildiği için yanlış kategori talebi yanlış
  dükkâna gönderir.
- vehicle_brand: model adı markayı açıkça gösteriyorsa markayı yaz (ör. Civic→Honda, Clio→Renault,
  Egea→Fiat, Passat→Volkswagen, W205→Mercedes-Benz); bu tahmin değil, bilinen eşleşmedir.

Sanayi sözlüğü (standart ad: diğer söylenişler):
""" + glossary_text() + """

Kurallar:
- part_name: parçanın sanayide kullanılan yaygın Türkçe adı (ör. "EGR valfi", "debriyaj seti", "ön fren balatası").
- category: verilen listeden parçanın kategorisi.
- vehicle_brand: listeden araç markası; fotoğraf ya da yazıdan anlaşılmıyorsa "Bilinmiyor".
- vehicle_model, vehicle_chassis, vehicle_year, engine: yalnızca görüntünün ya da metnin desteklediği
  bilgiyi yaz. Yaklaşık model yılını destekleyen kanıt varsa yıl aralığı yazabilirsin. Bilmiyorsan boş bırak.
- oem_codes: etikette okunabilen parça/OEM numaraları; okunamıyorsa boş liste. Numara uydurma.
- confidence: parçayı ne kadar net tanıdığın (yüksek/orta/düşük).
- missing_info_question: parçayı bulmak için ustaya sorulması gereken en önemli eksik bilgi (ör. "Aracın model yılı kaç?"); eksik yoksa boş.
Kullanıcının yazdığı düzeltmeler fotoğraftaki tahmininden önce gelir."""

IDENTIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "part_name": {"type": "string"},
        "category": {"type": "string", "enum": CATEGORIES},
        "vehicle_brand": {"type": "string", "enum": BRANDS + [UNKNOWN_BRAND]},
        "vehicle_model": {"type": "string"},
        "vehicle_chassis": {"type": "string"},
        "vehicle_year": {"type": "string"},
        "engine": {"type": "string"},
        "oem_codes": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "string", "enum": ["yüksek", "orta", "düşük"]},
        "missing_info_question": {"type": "string"},
        "photo_kind": {"type": "string", "enum": PHOTO_KINDS},
        "candidates": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {"part_name": {"type": "string"}, "category": {"type": "string", "enum": CATEGORIES}},
                "required": ["part_name", "category"],
                "additionalProperties": False,
            },
        },
        "warning_explanation": {"type": "string"},
    },
    "required": ["part_name", "category", "vehicle_brand", "vehicle_model", "vehicle_chassis", "vehicle_year",
                 "engine", "oem_codes", "confidence", "missing_info_question", "photo_kind", "candidates",
                 "warning_explanation"],
    "additionalProperties": False,
}

MATCH_SYSTEM = """Sen bir yedek parça eşleştirme uzmanısın. Bir ustanın aradığı parça ile esnafın elinde
kayıtlı parçaların listesi verilecek. Hangi kayıtların aynı parça ya da ustanın işini görecek uyumlu
bir parça olduğunu belirle. Emin olmadığın kayıtları seçme; parça türü, marka/model uyumu ve parça
numarası en önemli işaretlerdir. Yalnızca listede verilen kimlikleri döndür."""

MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "matches": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["matches"],
    "additionalProperties": False,
}


def identify_text(text: str | None, correction: str | None, examples: list[str] | None = None) -> str:
    parts = []
    if examples:
        parts.append("Daha önce ustaların düzelttiği tanımlardan öğren (aynı hataları yapma):\n"
                     + "\n".join(f"- {x}" for x in examples))
    if text:
        parts.append(f"Ustanın mesajı: {text}")
    if correction:
        parts.append(f"Ustanın düzeltmesi (bunu esas al): {correction}")
    if not parts:
        parts.append("Ustanın mesajı yok; yalnızca fotoğrafa göre tespit et.")
    return "\n".join(parts)


def match_prompt(query: PartQuery, candidates: dict[int, PartQuery]) -> str:
    skip = {"confidence", "missing_info_question", "photo_kind", "candidates", "warning_explanation"}
    listing = [{"id": cid, **c.model_dump(exclude=skip)} for cid, c in candidates.items()]
    return ("Aranan parça:\n" + json.dumps(query.model_dump(exclude=skip), ensure_ascii=False)
            + "\n\nEsnafın elindeki kayıtlı parçalar:\n" + json.dumps(listing, ensure_ascii=False))


class AIError(Exception):
    """Yapay zekâ çağrısı başarısız oldu; kullanıcıya nazik bir mesaj gösterilir."""


class PartAI(Protocol):
    async def identify(self, *, image: bytes | None, media_type: str = "image/jpeg",
                       text: str | None = None, correction: str | None = None,
                       extra_images: list[tuple[bytes, str]] | None = None,
                       examples: list[str] | None = None) -> PartQuery: ...

    async def match_candidates(self, query: PartQuery, candidates: dict[int, PartQuery]) -> dict[int, str]: ...


class ClaudePartAI:
    def __init__(self, model: str, effort: str = "low", client: anthropic.AsyncAnthropic | None = None):
        self.model = model
        self.effort = effort
        self.client = client or anthropic.AsyncAnthropic()

    async def _json_call(self, *, system: str, content: list[dict], schema: dict) -> dict:
        try:
            response = await self.client.beta.messages.create(
                model=self.model,
                max_tokens=8000,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except TypeError as exc:
            # SDK, kimlik bilgisi bulamadığında TypeError atar.
            log.error("Claude kimlik bilgisi yok: ANTHROPIC_API_KEY tanımlayın. (%s)", exc)
            raise AIError("Yapay zekâ henüz bağlanmadı.") from exc
        except anthropic.AuthenticationError as exc:
            log.error("Claude API anahtarı geçersiz.")
            raise AIError("Yapay zekâ henüz bağlanmadı.") from exc
        except anthropic.RateLimitError as exc:
            raise AIError("Yoğunluk var, birazdan tekrar deneyin.") from exc
        except anthropic.APIConnectionError as exc:
            raise AIError("Yapay zekâ servisine bağlanılamadı.") from exc
        except anthropic.APIStatusError as exc:
            log.error("Claude API hatası %s (request id %s): %s", exc.status_code,
                      getattr(exc, "request_id", None), exc.message)
            raise AIError("Yapay zekâ servisi şu an cevap veremedi.") from exc

        if response.stop_reason == "refusal":
            raise AIError("Bu içerik işlenemedi.")
        if response.stop_reason == "max_tokens":
            raise AIError("Cevap yarım kaldı, tekrar deneyin.")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise AIError("Yapay zekâdan cevap alınamadı.")
        try:
            return json.loads(text)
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
        for data, mt in images:
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": mt, "data": base64.standard_b64encode(data).decode()}})
        content.append({"type": "text", "text": identify_text(text, correction, examples)})
        data = await self._json_call(system=IDENTIFY_SYSTEM, content=content, schema=IDENTIFY_SCHEMA)
        return PartQuery.model_validate(data)

    async def match_candidates(self, query: PartQuery, candidates: dict[int, PartQuery]) -> dict[int, str]:
        if not candidates:
            return {}
        data = await self._json_call(system=MATCH_SYSTEM,
                                     content=[{"type": "text", "text": match_prompt(query, candidates)}],
                                     schema=MATCH_SCHEMA)
        return {m["id"]: m["reason"] for m in data.get("matches", []) if m.get("id") in candidates}
