"""Konum, dağıtım, süre dolumu, demo ve yönetim akışları."""
from __future__ import annotations

import random
import sqlite3
from types import SimpleNamespace

import pytest
from telegram import Update
from telegram.ext import CommandHandler

from varmi.demo_prices import CATEGORY_RANGES
from varmi.models import ALL_BRANDS, ALL_CATEGORIES, CATEGORIES, CITIES, PartQuery, part_key
from varmi.pricing import PriceRef
from varmi.store import DEMO_SELLERS, Store, StoreError

from .test_flow import (
    HEPSI_MOTOR, USTA, VW_MOTOR, Clock, cb, env, register, request_id_from, setup_network, text,
)

QUERY = PartQuery(part_name="EGR valfi", vehicle_brand="Volkswagen", vehicle_model="Passat", category="Motor")


def shop(store, uid, *, city="İstanbul", district="İkitelli", role="parcaci"):
    return store.upsert_user(user_id=uid, chat_id=uid, role=role, business=f"Dükkân {uid}",
                             city=city, district=district, brands=[ALL_BRANDS], categories=[ALL_CATEGORIES])


def request(store, uid=USTA, **options):
    return store.create_request(uid, QUERY, photo_file_id=None, raw_text=None, window_minutes=15, **options)


def sale(store, req, seller, price):
    store.record_delivery(req.id, seller)
    return store.add_offer(request_id=req.id, seller_id=seller, kind="satis", price=price, condition="muadil")


async def command(env, uid, name, *args, **user):
    msg = env.world.update(uid, text="/" + name, **user)
    await getattr(env.bot, f"cmd_{name}")(msg, env.world.ctx(uid, *args))


def test_folded_location_priority_and_city_scope():
    store = Store(":memory:", rng=random.Random(4))
    shop(store, USTA, city="İSTANBUL", district="İkitelli Şanayi", role="usta")
    shop(store, 2, city="istanbul", district="ikitelli sanayi")
    shop(store, 3, city="İstanbul", district="Kartal")
    shop(store, 4, city="Bursa", district="İkitelli Şanayi")
    store.add_surplus(4, QUERY, None)
    local = request(store)
    assert [u.id for u in store.pick_recipients(local, 10, priority_owner_ids=[4])] == [2, 3]
    national = request(store, scope="national")
    assert [u.id for u in store.pick_recipients(national, 3)] == [4, 2, 3]
    other_query = QUERY.model_copy(update={"part_name": "Motor kulağı"})
    store.add_surplus(4, other_query, None)
    assert store.surplus_candidates(local) == {}
    store.remove_surplus(store.surplus_of(4)[-1][0], 4)
    assert [u.id for u in store.pick_recipients(national, 3)] == [2, 3, 4]


async def test_city_buttons_other_district_and_national_draft(env):
    await command(env, USTA, "start")
    assert "Sadece denemek için: /demo" in env.world.last(USTA).text
    await cb(env, USTA, "role:usta")
    await text(env, USTA, "Kaya Oto")
    assert [label for label, _ in env.world.last(USTA).buttons()] == CITIES + ["Diğer il"]
    await cb(env, USTA, "city:other")
    await text(env, USTA, "Eskişehir")
    assert "Hangi sanayi sitesi / ilçe?" in env.world.last(USTA).text
    await text(env, USTA, "Teksan")
    await text(env, USTA, "Geç")
    user = env.store.get_user(USTA)
    assert (user.city, user.district, user.location) == ("Eskişehir", "Teksan", "Teksan, Eskişehir")
    shop(env.store, VW_MOTOR)

    await text(env, USTA, "passat egr lazım")
    assert "📍 Sadece ilimde" in env.world.last(USTA).text
    await cb(env, USTA, "q:opt")
    assert any("✅ 📍 Sadece ilimde" == label for label, _ in env.world.last(USTA).buttons())
    await cb(env, USTA, "q:back")
    await cb(env, USTA, "q:ok")
    assert VW_MOTOR not in env.world.inbox
    assert env.store.get_request(1).scope == "city"

    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:opt")
    await cb(env, USTA, "q:national")
    await cb(env, USTA, "q:fix")
    await text(env, USTA, "Passat değil Golf 7")
    await cb(env, USTA, "q:ok")
    rid = request_id_from(env, VW_MOTOR)
    assert env.store.get_request(rid).scope == "national"
    assert "Teksan, Eskişehir" in env.world.last(VW_MOTOR).text


def test_fair_rotation_cap_exact_exception_and_rolling_window():
    clock = Clock()
    store = Store(":memory:", clock=clock, rng=random.Random(1), seller_daily_cap=1)
    shop(store, USTA, role="usta")
    shop(store, 2)
    shop(store, 3)
    req = request(store)
    first, = store.pick_recipients(req, 1)
    store.record_delivery(req.id, first.id)
    second, = store.pick_recipients(request(store), 1, priority_owner_ids=[first.id])
    assert first.id != second.id
    assert store.pick_recipients(store.get_request(req.id), 1) == []
    store.add_surplus(first.id, QUERY, None)
    assert [u.id for u in store.pick_recipients(request(store), 1)] == [first.id]
    assert [r.id for r in store.open_requests_for_seller(second, max_recipients=1)] == [3]
    clock.now += 86400
    assert {u.id for u in store.pick_recipients(request(store), 2)} == {first.id, second.id}


def test_small_new_shop_and_response_bonuses_preserve_rotation():
    clock = Clock()
    store = Store(":memory:", clock=clock, rng=random.Random(1))
    shop(store, USTA, role="usta")
    shop(store, 2)
    clock.now += 8 * 86400
    shop(store, 3)
    shop(store, 4)
    old = request(store)
    store.record_delivery(old.id, 4)
    store.record_response(old.id, 4, "yok")
    clock.now += 86401
    assert [u.id for u in store.pick_recipients(request(store), 3)] == [4, 3, 2]
    store.record_delivery(request(store).id, 4)
    assert [u.id for u in store.pick_recipients(request(store), 3)] == [3, 2, 4]


async def test_budget_reprompts_and_store_rejects_over_budget(env):
    await setup_network(env)
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:opt")
    await cb(env, USTA, "q:budget")
    await text(env, USTA, "4,50")
    assert "kuruşsuz" in env.world.last(USTA).text
    await text(env, USTA, "4.200 TL")
    assert "💰 En fazla 4.200 TL" in env.world.last(USTA).text
    await cb(env, USTA, "q:ok")
    rid = request_id_from(env, VW_MOTOR)
    assert env.store.get_request(rid).max_price == 4200
    assert "💰 Bütçe: en fazla 4.200 TL" in env.world.last(VW_MOTOR).text
    await cb(env, VW_MOTOR, f"r:{rid}:var")
    await text(env, VW_MOTOR, "4201")
    assert "Ustanın bütçesi en fazla 4.200 TL" in env.world.last(VW_MOTOR).text
    assert not env.store.offers_for(rid)
    with pytest.raises(StoreError, match="bütçesi"):
        env.store.add_offer(request_id=rid, seller_id=VW_MOTOR, kind="satis", price=5000)
    await text(env, VW_MOTOR, "4200")
    await cb(env, VW_MOTOR, f"cd:{rid}:muadil")
    assert env.store.offers_for(rid)[0].price == 4200
    with pytest.raises(StoreError, match="zaten teklif"):
        env.store.add_offer(request_id=rid, seller_id=VW_MOTOR, kind="takas")


async def test_summary_marks_above_market_and_excludes_current_offer_from_median(env):
    shop(env.store, USTA, role="usta")
    for uid in (2, 3, 4, 5):
        shop(env.store, uid)
    past = request(env.store)
    sale(env.store, past, 2, 1000)
    sale(env.store, past, 3, 1000)
    req = request(env.store)
    cheap = sale(env.store, req, 2, 1000)
    exact_threshold = sale(env.store, req, 3, 1300)
    expensive = sale(env.store, req, 4, 1301)
    env.store.record_delivery(req.id, 5)
    swap = env.store.add_offer(request_id=req.id, seller_id=5, kind="takas", note="Far")
    await cb(env, USTA, f"ls:{req.id}")
    summary = env.world.last(USTA)
    assert "1. 🏆 en uygun" in summary.text
    assert "3. ⚠️ piyasanın üstünde" in summary.text
    assert summary.text.count("piyasanın üstünde") == 1
    assert [data for _, data in summary.buttons()] == [f"sel:{o.id}" for o in (cheap, exact_threshold, expensive, swap)]


async def test_ttl_closes_only_open_requests_and_notifies_once(env):
    shop(env.store, USTA, role="usta")
    shop(env.store, VW_MOTOR)
    req = request(env.store)
    offer = sale(env.store, req, VW_MOTOR, 3000)
    cancelled = request(env.store)
    env.store.cancel_request(cancelled.id, USTA)
    env.clock.now += 48 * 3600
    await command(env, USTA, "my_requests")
    assert "Açık talebin yok" in env.world.last(USTA).text
    for operation in (
        lambda: env.store.record_response(req.id, VW_MOTOR, "var"),
        lambda: env.store.add_offer(request_id=req.id, seller_id=VW_MOTOR, kind="satis", price=3000),
        lambda: env.store.select_offer(offer.id, USTA, 24),
    ):
        with pytest.raises(StoreError, match="süresi doldu"):
            operation()
    await env.bot.tick(env.world.ctx(0))
    await env.bot.tick(env.world.ctx(0))
    assert env.store.get_request(req.id).status == "expired"
    assert env.store.get_offer(offer.id).status == "closed"
    assert env.store.get_request(cancelled.id).status == "cancelled"
    assert [m.text for m in env.world.inbox[USTA] if "süresi doldu" in m.text] == [
        f"Talep #{req.id} süresi doldu, teklif seçilmedi. Yeniden aramak için fotoğraf at."]


async def test_demo_isolated_with_automatic_offers_selection_and_reputation(env):
    shop(env.store, VW_MOTOR)
    await command(env, USTA, "demo", full_name="Ada <Deneme>")
    user = env.store.get_user(USTA)
    assert (user.business, user.role, user.city, user.district, user.phone) == (
        "Demo – Ada <Deneme>", "usta", "İstanbul", "Demo", None)
    assert "talebin gerçek dükkânlara GİTMEZ" in env.world.last(USTA).text
    await text(env, USTA, "passat egr lazım")
    assert env.bot.ai.calls == 1
    env.bot.refs.refs[part_key(QUERY)] = PriceRef(3800, 4200, "test")
    await cb(env, USTA, "q:ok")
    req = env.store.get_request(1)
    assert req.is_demo and req.recipients == 3
    assert {u.id for u in env.store.pick_recipients(req, 25)} == set(DEMO_SELLERS)
    assert VW_MOTOR not in env.world.inbox
    await env.bot.tick(env.world.ctx(0))
    env.clock.now += 4
    await env.bot.tick(env.world.ctx(0))
    assert not env.store.offers_for(req.id)
    env.clock.now += 16
    await env.bot.tick(env.world.ctx(0))
    await env.bot.tick(env.world.ctx(0))
    offers = env.store.offers_for(req.id)
    assert 2 <= len(offers) <= 3 and all(o.seller_id in DEMO_SELLERS for o in offers)
    assert all(3800 <= o.price <= 4200 for o in offers if o.kind == "satis")
    assert len({o.condition for o in offers if o.kind == "satis"}) >= 2
    cards = [m for m in env.world.inbox[USTA] if "yeni teklif" in m.text]
    assert len(cards) == len(offers) and all("🧪 demo" in m.text for m in cards)
    assert not env.store.price_history(req.part_key)
    assert shop(env.store, 7).id == 7
    assert env.store.open_requests_for_seller(env.store.get_user(7)) == []

    await command(env, USTA, "demo_off")
    assert not env.store.get_user(USTA).is_demo
    with pytest.raises(StoreError, match="/profil"):
        request(env.store)
    await cb(env, USTA, f"sel:{offers[0].id}")
    assert "Demo dükkân — gerçek kullanımda burada" in env.world.last(USTA).text
    assert all(uid not in env.world.inbox for uid in DEMO_SELLERS)
    env.clock.now += 59
    await env.bot.tick(env.world.ctx(0))
    assert "ulaştı mı" not in env.world.last(USTA).text
    env.clock.now += 1
    await env.bot.tick(env.world.ctx(0))
    followup = env.world.last(USTA)
    assert "ulaştı mı" in followup.text
    await cb(env, USTA, next(data for _, data in followup.buttons() if data.endswith(":ok")))
    assert env.store.seller_reputation(offers[0].seller_id) == (1, 1)
    assert env.store.seller_reputation(VW_MOTOR) == (0, 0)
    stats = env.store.stats()
    assert stats["demo_talep"] == 1 and stats["kullanici"] == 2
    assert all(stats[key] == 0 for key in ("talep", "teklif", "eslesme", "sorunsuz_teslim"))

    await command(env, USTA, "profile")
    await cb(env, USTA, "prof:edit")
    await cb(env, USTA, "role:usta")
    await text(env, USTA, "Gerçek Dükkân")
    await cb(env, USTA, "city:0")
    await text(env, USTA, "İkitelli")
    await text(env, USTA, "Geç")
    real = request(env.store)
    assert {u.id for u in env.store.pick_recipients(real, 25, priority_owner_ids=list(DEMO_SELLERS))} == {2, 7}


async def test_demo_respects_budget_and_hourly_ai_limit(env):
    await command(env, USTA, "demo")
    object.__setattr__(env.bot.s, "user_hourly_ai_limit", 1)
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:opt")
    await cb(env, USTA, "q:budget")
    await text(env, USTA, "1000")
    await cb(env, USTA, "q:ok")
    env.clock.now += 40
    await env.bot.tick(env.world.ctx(0))
    prices = [offer.price for offer in env.store.offers_for(1) if offer.kind == "satis"]
    assert len(prices) >= 2 and all(750 <= price <= 1000 for price in prices)
    await text(env, USTA, "passat başka parça lazım")
    assert "çok fazla" in env.world.last(USTA).text
    for is_demo in (False, True):
        with env.store.ai_usage_scope(is_demo=is_demo):
            env.store.add_ai_usage(model="test", input_tokens=1, output_tokens=1, cached_tokens=0, cost_usd=0.1)
    assert env.store.stats()["ai_cagri"] == 1 and env.store.ai_spent_usd() == pytest.approx(0.2)


async def test_every_demo_part_has_two_offers_within_twenty_seconds(env):
    await command(env, USTA, "demo")
    env.store.rng.seed(41)
    cases = [
        ("Sağ ön far", "Aydınlatma", (1500, 9000)),
        ("Ön fren balatası", "Fren", (600, 2500)),
        ("Otomatik şanzıman", "Şanzıman / Debriyaj", (15000, 60000)),
        ("Kategorisiz örnek parça", "Tanımsız kategori", CATEGORY_RANGES["Diğer"]),
        *(("Sözlük dışı parça", cat, CATEGORY_RANGES[cat]) for cat in CATEGORIES),
    ]
    requests = []
    for part, category, bounds in cases:
        query = PartQuery(part_name=part, category=category, vehicle_brand="Bilinmiyor")
        req = env.store.create_request(USTA, query, photo_file_id=None, raw_text=None, window_minutes=15)
        requests.append((req, bounds))

    env.clock.now += 4
    await env.bot.tick(env.world.ctx(0))
    assert all(not env.store.offers_for(req.id) for req, _ in requests)
    # En geç 15. saniyede vadesi gelen işler, 5 saniyelik bir sonraki tick'te işlenir.
    for _ in range(3):
        env.clock.now += 5
        await env.bot.tick(env.world.ctx(0))
    before = [len(env.store.offers_for(req.id)) for req, _ in requests]
    await env.bot.tick(env.world.ctx(0))
    assert [len(env.store.offers_for(req.id)) for req, _ in requests] == before
    for req, (low, high) in requests:
        offers = env.store.offers_for(req.id)
        sales = [offer for offer in offers if offer.kind == "satis"]
        assert 2 <= len(offers) <= 3 and len(sales) >= 1
        assert len({offer.seller_id for offer in offers}) == len(offers)
        assert all(low <= offer.price <= high for offer in sales), req.query.part_name
        assert all(5 <= offer.response_seconds <= 20 for offer in offers)
    cards = [message for message in env.world.inbox[USTA] if "yeni teklif" in message.text]
    assert len(cards) == sum(before)


async def test_admin_block_unblock_and_user_listing(env):
    await setup_network(env)
    await text(env, USTA, "passat egr lazım")
    await cb(env, USTA, "q:ok")
    rid = request_id_from(env, VW_MOTOR)
    await command(env, USTA, "block", str(VW_MOTOR))
    assert env.store.get_user(VW_MOTOR)
    await command(env, 99, "block", str(VW_MOTOR))
    assert "Hesabın askıya alındı" in env.world.last(VW_MOTOR).text
    await cb(env, VW_MOTOR, f"r:{rid}:var")
    assert "askıya alındı" in env.world.callback_answers[VW_MOTOR][-1]
    with pytest.raises(StoreError, match="askıya"):
        env.store.add_offer(request_id=rid, seller_id=VW_MOTOR, kind="satis", price=1000)
    await command(env, VW_MOTOR, "demo")
    with pytest.raises(StoreError, match="askıya"):
        request(env.store, uid=VW_MOTOR)
    req = request(env.store)
    assert VW_MOTOR not in {u.id for u in env.store.pick_recipients(req, 25, priority_owner_ids=[VW_MOTOR])}
    await command(env, 99, "users")
    listing = env.world.last(99).text
    assert "Yılmaz VW Parça" in listing and "İstanbul / İkitelli" in listing
    assert "Kategori: 1 · Aktif: askıda · Demo: hayır" in listing
    await command(env, 99, "unblock", str(VW_MOTOR))
    await cb(env, VW_MOTOR, f"r:{rid}:var")
    assert "fiyatın kaç TL" in env.world.last(VW_MOTOR).text


async def test_invite_referral_survives_registration_and_is_not_overwritten(env):
    await command(env, USTA, "invite")
    assert env.world.last(USTA).text == f"Parçacı arkadaşını davet et\nhttps://t.me/VarMiTestBot?start=ref_{USTA}"
    await command(env, VW_MOTOR, "start", f"ref_{USTA}")
    user = await register(env, VW_MOTOR, "parcaci", "Yeni Dükkân", ["Hepsi"], ["Hepsi"])
    assert user.referred_by == USTA
    await command(env, VW_MOTOR, "start", f"ref_{HEPSI_MOTOR}")
    assert env.store.get_user(VW_MOTOR).referred_by == USTA
    await command(env, HEPSI_MOTOR, "start", f"ref_{HEPSI_MOTOR}")
    await command(env, HEPSI_MOTOR, "demo")
    assert env.store.get_user(HEPSI_MOTOR).referred_by is None


async def test_public_commands_in_menu_and_all_commands_private(env):
    handlers, menu = [], []

    async def set_my_commands(commands):
        menu.extend(command.command for command in commands)

    app = SimpleNamespace(add_handler=handlers.append, add_error_handler=lambda _: None,
                          job_queue=SimpleNamespace(run_repeating=lambda *_, **__: None),
                          bot=SimpleNamespace(set_my_commands=set_my_commands))
    env.bot.register(app)
    await env.bot.post_init(app)
    public = {"demo", "demo_kapat", "davet"}
    admin = {"kullanicilar", "engelle", "ac"}
    assert public <= set(menu) and not admin & set(menu)
    await command(env, USTA, "help")
    assert all(f"/{name}" in env.world.last(USTA).text for name in public)

    commands = [handler for handler in handlers if isinstance(handler, CommandHandler)]
    assert public | admin <= set().union(*(handler.commands for handler in commands))
    for chat_type in ("private", "group"):
        update = Update.de_json(
            {"update_id": 1, "message": {"message_id": 1, "date": 1, "chat": {"id": 1, "type": chat_type}}}, None)
        assert all(bool(handler.filters.check_update(update)) == (chat_type == "private") for handler in commands)


def test_migration_preserves_legacy_location_and_request(tmp_path):
    path = tmp_path / "legacy.sqlite"
    clock = Clock()
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, role TEXT NOT NULL, business TEXT NOT NULL,
            location TEXT NOT NULL, brands TEXT NOT NULL DEFAULT '', categories TEXT NOT NULL DEFAULT '',
            phone TEXT, username TEXT, active INTEGER NOT NULL DEFAULT 1, consent_at REAL NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE requests (
            id INTEGER PRIMARY KEY, requester_id INTEGER NOT NULL REFERENCES users(id), photo_file_id TEXT,
            raw_text TEXT, query_json TEXT NOT NULL, part_key TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
            recipients INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
            summary_due_at REAL NOT NULL, summary_sent INTEGER NOT NULL DEFAULT 0
        );
    """)
    db.execute("INSERT INTO users VALUES (1, 1, 'usta', 'Kaya', 'İkitelli, 3. blok', '', '', '0555', NULL, 1, ?, ?)",
               (clock(), clock()))
    db.execute("INSERT INTO requests VALUES (1, 1, NULL, 'eski EGR', ?, ?, 'open', 0, ?, ?, 0)",
               (QUERY.model_dump_json(), part_key(QUERY), clock(), clock() + 900))
    db.commit()
    db.close()

    for _ in range(2):
        store = Store(path, clock=clock)
        user = store.get_user(1)
        assert (user.location, user.district, user.city, user.phone) == ("İkitelli, 3. blok", "İkitelli, 3. blok", "", "0555")
        req = store.get_request(1)
        assert req.raw_text == "eski EGR" and req.scope == "national" and req.max_price is None
        assert not req.is_demo and user.referred_by is None
        store.db.close()
