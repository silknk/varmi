"""Telegram'a bağlanmadan bot akışlarını sınamak için hafif sahte nesneler."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from types import SimpleNamespace

from varmi.models import PartCandidate, PartQuery

_ids = itertools.count(1000)


@dataclass
class Sent:
    chat_id: int
    text: str
    markup: object = None
    photo: str | None = None

    def buttons(self) -> list[tuple[str, str]]:
        if not hasattr(self.markup, "inline_keyboard"):
            return []
        return [(b.text, b.callback_data) for row in self.markup.inline_keyboard for b in row]


class FakeMessage:
    def __init__(self, world: "World", chat_id: int, text: str = "", **extra):
        self.world, self.chat_id, self.text, self.message_id = world, chat_id, text, next(_ids)
        self.caption = extra.get("caption")
        self.photo = extra.get("photo", [])
        self.document = extra.get("document")
        self.contact = extra.get("contact")

    async def reply_text(self, text, parse_mode=None, reply_markup=None, **_):
        return self.world.record(self.chat_id, text, reply_markup)

    async def edit_text(self, text, parse_mode=None, reply_markup=None, **_):
        return self.world.record(self.chat_id, text, reply_markup)


class FakeBot:
    username = "VarMiTestBot"

    def __init__(self, world: "World"):
        self.world = world

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None, **_):
        if chat_id in self.world.blocked:
            from telegram.error import Forbidden
            raise Forbidden("bot was blocked by the user")
        return self.world.record(chat_id, text, reply_markup)

    async def send_photo(self, chat_id, photo, caption=None, parse_mode=None, reply_markup=None, **_):
        if chat_id in self.world.blocked:
            from telegram.error import Forbidden
            raise Forbidden("bot was blocked by the user")
        return self.world.record(chat_id, caption or "", reply_markup, photo=photo)

    async def send_document(self, chat_id, document, **_):
        return self.world.record(chat_id, "", None, photo=document)

    async def get_file(self, file_id):
        async def download_as_bytearray():
            return bytearray(b"\xff\xd8fake-jpeg")
        return SimpleNamespace(download_as_bytearray=download_as_bytearray)


@dataclass
class World:
    """Bir test senaryosunun tüm sohbetleri: kim ne mesaj aldı."""
    inbox: dict[int, list[Sent]] = field(default_factory=dict)
    user_data: dict[int, dict] = field(default_factory=dict)
    blocked: set[int] = field(default_factory=set)
    callback_answers: dict[int, list[str]] = field(default_factory=dict)

    def record(self, chat_id, text, markup=None, photo=None) -> FakeMessage:
        self.inbox.setdefault(chat_id, []).append(Sent(chat_id, text, markup, photo))
        return FakeMessage(self, chat_id, text)

    def last(self, chat_id) -> Sent:
        return self.inbox[chat_id][-1]

    def ctx(self, user_id, *args):
        return SimpleNamespace(user_data=self.user_data.setdefault(user_id, {}), bot=FakeBot(self), args=list(args))

    def update(self, user_id, *, text=None, photo=None, caption=None, contact=None, callback=None, username=None,
               full_name=None):
        tg_user = SimpleNamespace(id=user_id, username=username, full_name=full_name or f"Kullanıcı {user_id}")
        chat = SimpleNamespace(id=user_id)
        msg = FakeMessage(self, user_id, text or "", caption=caption,
                          photo=[SimpleNamespace(file_id=photo)] if photo else [], contact=contact)
        cq = None
        if callback:
            async def answer(text=None, **_):
                if text:
                    self.callback_answers.setdefault(user_id, []).append(text)

            async def edit_markup(*a, **k):
                return None
            cq = SimpleNamespace(data=callback, answer=answer, edit_message_reply_markup=edit_markup, message=msg)
        return SimpleNamespace(effective_user=tg_user, effective_chat=chat, message=msg, effective_message=msg,
                               callback_query=cq)


class FakeAI:
    """Metindeki anahtar kelimelere göre parça bilgisi döndürür."""

    def __init__(self):
        self.calls = 0
        self.last: dict = {}
        self.result: PartQuery | None = None

    async def identify(self, *, image=None, media_type="image/jpeg", text=None, correction=None,
                       extra_images=None, examples=None) -> PartQuery:
        self.calls += 1
        self.last = {"image": image, "extra_images": extra_images or [], "examples": examples or [],
                     "correction": correction}
        if self.result is not None:
            return self.result.model_copy(deep=True)
        source = (correction or text or "").lower()
        if source == "passat ön taraf ses yapıyor":
            return PartQuery(
                part_name="", vehicle_brand="Volkswagen", vehicle_model="Passat", confidence="düşük",
                candidates=[PartCandidate(part_name="Z rotu", category="Süspansiyon / Direksiyon"),
                            PartCandidate(part_name="Rotil", category="Süspansiyon / Direksiyon")],
            )
        if "debriyaj" in source:
            return PartQuery(part_name="Debriyaj seti", category="Şanzıman / Debriyaj", vehicle_brand="Renault",
                             vehicle_model="Clio 4", vehicle_year="2017")
        return PartQuery(part_name="EGR valfi", category="Motor", vehicle_brand="Volkswagen",
                         vehicle_model="Golf 7" if "golf" in source else "Passat", vehicle_year="2015",
                         engine="1.6 TDI", oem_codes=["03L131501"] if image else [])

    async def transcribe(self, audio, *, seconds=0, filename="ses.ogg"):
        self.transcribed = getattr(self, "transcribed", 0) + 1
        return getattr(self, "voice_text", "2015 passat egr lazım")

    async def match_candidates(self, query, candidates):
        return {cid: "aynı parça" for cid, c in candidates.items() if c.part_name == query.part_name}
