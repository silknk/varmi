"""Uçtan uca senaryo: kayıt → fotoğrafla talep → dağıtım → teklif → seçim → takip."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from varmi.bot import VarmiBot
from varmi.config import Settings
from varmi.models import BRANDS, CATEGORIES, PartQuery
from varmi.pricing import PriceRefs
from varmi.store import Store

from .fakes import FakeAI, World

USTA, VW_MOTOR, RENAULT_SANZ, HEPSI_MOTOR, BLOCKED = 1, 2, 3, 4, 5


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env():
    clock = Clock()
    store = Store(":memory:", clock=clock)
    settings = Settings(telegram_token="x", admin_ids=frozenset({99}), offer_window_minutes=15,
                        followup_hours=24, max_recipients=25)
    bot = VarmiBot(settings, store, FakeAI(), PriceRefs(None))
    return SimpleNamespace(bot=bot, store=store, world=World(), clock=clock)


def resolve(env, uid, data):
    """'q:ok' ya da 'cd:5:cikma' gibi kısa veriyi ekrandaki son kartın tam düğme verisine çevirir."""
    if data.startswith(("q:", "cd:", "del:")):
        for sent in reversed(env.world.inbox.get(uid, [])):
            for _, d in sent.buttons():
                if d == data or d.startswith(data + ":"):
                    return d
    return data


async def cb(env, uid, data):
    await env.bot.on_callback(env.world.update(uid, callback=resolve(env, uid, data)), env.world.ctx(uid))


async def text(env, uid, value):
    await env.bot.on_text(env.world.update(uid, text=value), env.world.ctx(uid))


async def register(env, uid, role, business, brands=(), cats=(), phone=None):
    w, b = env.world, env.bot
    await b.cmd_start(w.update(uid, text="/start", username=f"user{uid}"), w.ctx(uid))
    await cb(env, uid, f"role:{role}")
    await text(env, uid, business)
    await cb(env, uid, "city:0")
    await text(env, uid, "İkitelli Oto Sanayi")
    if role != "usta":
        for brand in brands:
            await cb(env, uid, "br:all" if brand == "Hepsi" else f"br:{BRANDS.index(brand)}")
        await cb(env, uid, "br:ok")
        for cat in cats:
            await cb(env, uid, "ct:all" if cat == "Hepsi" else f"ct:{CATEGORIES.index(cat)}")
        await cb(env, uid, "ct:ok")
    if phone:
        contact = SimpleNamespace(phone_number=phone, user_id=uid)
        await b.on_contact(w.update(uid, contact=contact), w.ctx(uid))
    else:
        await text(env, uid, "Geç")
    user = env.store.get_user(uid)
    assert user is not None, w.inbox.get(uid)
    return user


async def setup_network(env):
    await register(env, USTA, "usta", "Kaya Oto Tamir", phone="+905551112233")
    await register(env, VW_MOTOR, "parcaci", "Yılmaz VW Parça", ["Volkswagen", "Audi"], ["Motor"], "+905550000002")
    await register(env, RENAULT_SANZ, "parcaci", "Demir Şanzıman", ["Renault"], ["Şanzıman / Debriyaj"])
    await register(env, HEPSI_MOTOR, "ikisi", "Çıkmacı Ali", ["Hepsi"], ["Motor", "Fren"])
    await register(env, BLOCKED, "parcaci", "Kapalı Dükkân", ["Hepsi"], ["Hepsi"])
    env.world.blocked.add(BLOCKED)


def request_id_from(env, uid) -> int:
    for sent in reversed(env.world.inbox[uid]):
        for _, data in sent.buttons():
            if data.startswith("r:"):
                return int(data.split(":")[1])
    raise AssertionError("talep mesajı yok")


@pytest.mark.asyncio
async def test_registration_stores_brands_and_categories(env):
    await setup_network(env)
    vw = env.store.get_user(VW_MOTOR)
    assert vw.brands == ["Volkswagen", "Audi"] and vw.categories == ["Motor"]
    assert vw.phone == "+905550000002"
    assert env.store.get_user(HEPSI_MOTOR).brands == ["HEPSI"]
    assert env.store.get_user(USTA).role == "usta"


@pytest.mark.asyncio
async def test_full_flow_photo_to_followup(env):
    await setup_network(env)
    w, b = env.world, env.bot

    # Usta fotoğraf atar, bot parçayı tanır ve onay ister
    await b.on_photo(w.update(USTA, photo="PHOTO_EGR", caption="passat egr lazım"), w.ctx(USTA))
    card = w.last(USTA)
    assert "EGR valfi" in card.text and any(d.startswith("q:ok:") for _, d in card.buttons())
    await cb(env, USTA, "q:ok")
    assert "2 dükkâna gitti" in w.last(USTA).text  # VW+Motor, Hepsi+Motor; botu engelleyen atlandı, şanzımancı almadı

    # Doğru kategori/marka dükkânlarına fotoğrafla gider, diğerlerine gitmez
    assert w.last(VW_MOTOR).photo == "PHOTO_EGR"
    assert w.last(HEPSI_MOTOR).photo == "PHOTO_EGR"
    assert not any(s.photo for s in w.inbox[RENAULT_SANZ])
    rid = request_id_from(env, VW_MOTOR)

    # Parçacı 1: Var → fiyat → durum
    env.clock.now += 420
    await cb(env, VW_MOTOR, f"r:{rid}:var")
    await text(env, VW_MOTOR, "4.200 TL")
    await cb(env, VW_MOTOR, f"cd:{rid}:cikma")
    offer_msg = w.last(USTA)
    assert "4.200 TL" in offer_msg.text and "Çıkma" in offer_msg.text and "7 dk" in offer_msg.text
    sel_vw = next(d for t, d in offer_msg.buttons() if d.startswith("sel:"))

    # Parçacı 2: Var, daha pahalı → fiyat karşılaştırması görünür
    await cb(env, HEPSI_MOTOR, f"r:{rid}:var")
    await text(env, HEPSI_MOTOR, "5000")
    await cb(env, HEPSI_MOTOR, f"cd:{rid}:orijinal")
    assert "5.000 TL" in w.last(USTA).text

    # Aynı parçacı ikinci kez teklif veremez
    await cb(env, HEPSI_MOTOR, f"r:{rid}:var")
    await text(env, HEPSI_MOTOR, "4000")
    await cb(env, HEPSI_MOTOR, f"cd:{rid}:orijinal")
    assert "zaten teklif" in w.last(HEPSI_MOTOR).text

    # Süre dolunca sıralı özet gelir, en ucuz en üstte
    env.clock.now += 15 * 60
    await b.tick(w.ctx(0))
    summary = w.last(USTA)
    assert summary.text.index("4.200 TL") < summary.text.index("5.000 TL")
    assert "en uygun" in summary.text

    # Usta seçer → iletişim bilgileri karşılıklı paylaşılır
    await cb(env, USTA, sel_vw)
    assert "+905550000002" in w.last(USTA).text
    assert "teklifin seçildi" in w.last(VW_MOTOR).text and "+905551112233" in w.last(VW_MOTOR).text
    assert "başka bir teklifle kapandı" in w.last(HEPSI_MOTOR).text

    # Kapanmış talebe cevap verilemez
    await cb(env, RENAULT_SANZ, f"r:{rid}:var")
    assert env.store.offers_for(rid)[0].status == "selected"

    # 24 saat sonra takip sorusu → güven puanı
    env.clock.now += 24 * 3600
    await b.tick(w.ctx(0))
    follow = w.last(USTA)
    assert "ulaştı mı" in follow.text
    ok_cb = next(d for t, d in follow.buttons() if d.endswith(":ok"))
    await cb(env, USTA, ok_cb)
    assert env.store.seller_reputation(VW_MOTOR) == (1, 1)

    stats = env.store.stats()
    assert stats["talep"] == 1 and stats["teklif"] == 2 and stats["eslesme"] == 1
    assert stats["ilk_teklif_ort_dk"] == 7.0


@pytest.mark.asyncio
async def test_correction_reidentifies(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await b.on_photo(w.update(USTA, photo="P1"), w.ctx(USTA))
    await cb(env, USTA, "q:fix")
    await text(env, USTA, "Passat değil golf 7")
    assert "Golf 7" in w.last(USTA).text


@pytest.mark.asyncio
async def test_surplus_matched_by_ai_goes_first_even_outside_category(env):
    await setup_network(env)
    w, b = env.world, env.bot
    # VW/Motor parçacısının elinde atıl bir Renault debriyaj seti var (farklı kategori!)
    env.store.add_surplus(VW_MOTOR, PartQuery(part_name="Debriyaj seti", category="Şanzıman / Debriyaj",
                                              vehicle_brand="Renault", vehicle_model="Clio IV"), None)
    await text(env, USTA, "clio 4 debriyaj seti lazım")
    await cb(env, USTA, "q:ok")
    got = w.last(VW_MOTOR)
    assert "Kayıtlı fazla parçanla eşleşti" in got.text
    assert any("Debriyaj" in s.text for s in w.inbox[RENAULT_SANZ])  # kategori dükkânı da alır


@pytest.mark.asyncio
async def test_surplus_flow_via_command(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await b.cmd_surplus(w.update(RENAULT_SANZ, text="/fazla"), w.ctx(RENAULT_SANZ))
    await b.on_photo(w.update(RENAULT_SANZ, photo="P_DEB", caption="debriyaj"), w.ctx(RENAULT_SANZ))
    await cb(env, RENAULT_SANZ, "q:ok")
    assert "Kaydettim" in w.last(RENAULT_SANZ).text
    assert len(env.store.surplus_of(RENAULT_SANZ)) == 1


@pytest.mark.asyncio
async def test_no_sellers_keeps_request_open(env):
    await register(env, USTA, "usta", "Kaya Oto Tamir")
    await text(env, USTA, "passat egr valfi")
    await cb(env, USTA, "q:ok")
    assert "kayıtlı dükkân yok" in env.world.last(USTA).text


@pytest.mark.asyncio
async def test_delete_user_data(env):
    await setup_network(env)
    await env.bot.cmd_delete(env.world.update(VW_MOTOR, text="/sil"), env.world.ctx(VW_MOTOR))
    await cb(env, VW_MOTOR, "del:yes")
    assert env.store.get_user(VW_MOTOR) is None


@pytest.mark.asyncio
async def test_corrections_are_learned_and_reused(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:fix")
    await text(env, USTA, "golf 7 olacak")
    await cb(env, USTA, "q:ok")
    assert env.store.stats()["duzeltme"] == 1
    # bir sonraki tanımada bu düzeltme yapay zekâya örnek olarak gider
    await text(env, USTA, "başka bir egr lazım")
    examples = b.ai.last["examples"]
    assert len(examples) == 1 and "golf 7 olacak" in examples[0] and "Golf 7" in examples[0]


@pytest.mark.asyncio
async def test_confirm_without_correction_learns_nothing(env):
    await setup_network(env)
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:ok")
    assert env.store.stats()["duzeltme"] == 0


@pytest.mark.asyncio
async def test_extra_label_photo_is_sent_with_first(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await b.on_photo(w.update(USTA, photo="P_PART"), w.ctx(USTA))
    assert any(t == "📷 Fotoğraf ekle" for t, _ in w.last(USTA).buttons())
    await cb(env, USTA, "q:add")
    await b.on_photo(w.update(USTA, photo="P_LABEL"), w.ctx(USTA))
    assert b.ai.last["image"] and len(b.ai.last["extra_images"]) == 1
    await cb(env, USTA, "q:ok")
    rid = request_id_from(env, VW_MOTOR)
    assert env.store.get_request(rid).photo_file_id == "P_PART"


@pytest.mark.asyncio
async def test_text_then_photo_uses_photo_as_main(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:add")
    await b.on_photo(w.update(USTA, photo="P_LATE"), w.ctx(USTA))
    assert b.ai.last["image"] and b.ai.last["extra_images"] == []
    await cb(env, USTA, "q:ok")
    assert w.last(VW_MOTOR).photo == "P_LATE"


@pytest.mark.asyncio
async def test_user_hourly_ai_limit(env):
    await setup_network(env)
    object.__setattr__(env.bot.s, "user_hourly_ai_limit", 2)
    for _ in range(3):
        await text(env, USTA, "passat egr lazım")
    assert "çok fazla" in env.world.last(USTA).text
    assert env.bot.ai.calls == 2
    env.clock.now += 3601
    await text(env, USTA, "passat egr lazım")
    assert env.bot.ai.calls == 3


@pytest.mark.asyncio
async def test_stale_confirm_card_is_rejected(env):
    await setup_network(env)
    w = env.world
    await text(env, USTA, "passat egr lazım")
    old_ok = resolve(env, USTA, "q:ok")
    await text(env, USTA, "clio 4 debriyaj seti")      # yeni taslak
    await cb(env, USTA, old_ok)                          # eski kartın düğmesi
    assert env.store.stats()["talep"] == 0
    await cb(env, USTA, "q:ok")                          # yeni kart
    assert env.store.get_request(1).query.part_name == "Debriyaj seti"


@pytest.mark.asyncio
async def test_deleted_seller_offer_cannot_be_selected(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:ok")
    rid = request_id_from(env, VW_MOTOR)
    await cb(env, VW_MOTOR, f"r:{rid}:var")
    await text(env, VW_MOTOR, "4200")
    await cb(env, VW_MOTOR, f"cd:{rid}:cikma")
    sel = next(d for _, d in w.last(USTA).buttons() if d.startswith("sel:"))
    await b.cmd_delete(w.update(VW_MOTOR, text="/sil"), w.ctx(VW_MOTOR))
    await cb(env, VW_MOTOR, "del:yes")
    await cb(env, USTA, sel)
    assert env.store.get_request(rid).status == "open"   # talep kilitlenmedi, başka teklif seçilebilir


@pytest.mark.asyncio
async def test_new_seller_gets_open_requests(env):
    await register(env, USTA, "usta", "Kaya Oto Tamir")
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:ok")
    assert "kayıtlı dükkân yok" in env.world.last(USTA).text
    await register(env, VW_MOTOR, "parcaci", "Yılmaz VW Parça", ["Volkswagen"], ["Motor"])
    rid = request_id_from(env, VW_MOTOR)
    assert env.store.get_request(rid).recipients == 1


@pytest.mark.asyncio
async def test_followup_answer_only_once(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:ok")
    rid = request_id_from(env, VW_MOTOR)
    await cb(env, VW_MOTOR, f"r:{rid}:var")
    await text(env, VW_MOTOR, "4200")
    await cb(env, VW_MOTOR, f"cd:{rid}:cikma")
    sel = next(d for _, d in w.last(USTA).buttons() if d.startswith("sel:"))
    await cb(env, USTA, sel)
    match_id = 1
    await cb(env, USTA, f"fu:{match_id}:ok")             # takip sorusu gelmeden cevap verilemez
    assert env.store.seller_reputation(VW_MOTOR) == (0, 0)
    env.clock.now += 25 * 3600
    await b.tick(w.ctx(0))
    await cb(env, USTA, f"fu:{match_id}:ok")
    await cb(env, USTA, f"fu:{match_id}:problem")        # ikinci cevap yok sayılır
    assert env.store.seller_reputation(VW_MOTOR) == (1, 1)


@pytest.mark.asyncio
async def test_district_typo_suggestion(env):
    w, b = env.world, env.bot
    await b.cmd_start(w.update(7, text="/start", username="u7"), w.ctx(7))
    await cb(env, 7, "role:usta")
    await text(env, 7, "Ravza Oto")
    await cb(env, 7, "city:0")
    await text(env, 7, "Ikiyelli")
    assert "İkitelli" in w.last(7).text
    await cb(env, 7, "dist:pick:İkitelli")
    assert w.ctx(7).user_data["onb"]["district"] == "İkitelli"


async def voice(env, uid, seconds=5):
    upd = env.world.update(uid)
    upd.message.voice = SimpleNamespace(file_id="VOICE", duration=seconds)
    upd.message.audio = None
    await env.bot.on_voice(upd, env.world.ctx(uid))


@pytest.mark.asyncio
async def test_voice_message_becomes_request(env):
    await setup_network(env)
    await voice(env, USTA)
    texts = [m.text for m in env.world.inbox[USTA]]
    assert any("Anladığım" in t and "passat egr" in t for t in texts)
    assert "EGR valfi" in env.world.last(USTA).text
    await cb(env, USTA, "q:ok")
    assert env.store.get_request(1).query.part_name == "EGR valfi"


@pytest.mark.asyncio
async def test_voice_too_long_and_during_correction(env):
    await setup_network(env)
    await voice(env, USTA, seconds=120)
    assert "1 dakika" in env.world.last(USTA).text
    assert getattr(env.bot.ai, "transcribed", 0) == 0
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:fix")
    env.bot.ai.voice_text = "golf 7 2016"
    await voice(env, USTA)
    assert env.bot.ai.last["correction"] == "golf 7 2016"


@pytest.mark.asyncio
async def test_double_tap_confirm_creates_one_request(env):
    import asyncio
    await setup_network(env)
    await text(env, USTA, "passat egr lazım")
    ok = resolve(env, USTA, "q:ok")
    await asyncio.gather(cb(env, USTA, ok), cb(env, USTA, ok), cb(env, USTA, ok))
    assert env.store.get_request(1) is not None and env.store.get_request(2) is None


@pytest.mark.asyncio
async def test_old_delete_card_cannot_delete_new_account(env):
    await setup_network(env)
    w, b = env.world, env.bot
    await b.cmd_delete(w.update(USTA, text="/sil"), w.ctx(USTA))
    old_yes = resolve(env, USTA, "del:yes")
    await b.cmd_delete(w.update(USTA, text="/sil"), w.ctx(USTA))
    await cb(env, USTA, "del:yes")
    assert env.store.get_user(USTA) is None
    await register(env, USTA, "usta", "Kaya Oto Tamir")
    await cb(env, USTA, old_yes)
    assert env.store.get_user(USTA) is not None


@pytest.mark.asyncio
async def test_result_of_superseded_query_is_dropped(env):
    import asyncio
    await setup_network(env)
    gate = asyncio.Event()
    real = env.bot.ai.identify

    async def slow(**kw):
        if kw.get("text") == "passat egr lazım":
            await gate.wait()
        return await real(**kw)
    env.bot.ai.identify = slow
    first = asyncio.create_task(text(env, USTA, "passat egr lazım"))
    await asyncio.sleep(0)
    await text(env, USTA, "clio 4 debriyaj seti")
    gate.set()
    await first
    await cb(env, USTA, "q:ok")
    assert env.store.get_request(1).query.part_name == "Debriyaj seti"
