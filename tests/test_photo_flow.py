"""Fotoğraf türleri, aday seçimleri ve eski kart kontrolleri."""
import pytest

from varmi.models import PartCandidate, PartQuery

from .test_flow import USTA, cb, env, text


async def photo(env):
    await env.bot.on_photo(env.world.update(USTA, photo="foto"), env.world.ctx(USTA))


def choices(env):
    return [(label, data) for label, data in env.world.last(USTA).buttons() if data.startswith("q:pick:")]


@pytest.mark.parametrize(("kind", "part", "code"), [
    ("tek_parca", "EGR valfi", ""),
    ("etiket_numara", "EGR valfi", "03L 131.501"),
])
async def test_single_part_or_label_confirms_with_oem(env, kind, part, code):
    env.store.enable_demo(USTA, USTA, "Usta")
    env.bot.ai.result = PartQuery(part_name=part, vehicle_brand="Volkswagen", category="Motor",
                                 photo_kind=kind, oem_codes=[code] if code else [], confidence="yüksek")
    await photo(env)
    assert choices(env) == []
    assert env.store.get_request(1) is None
    assert part in env.world.last(USTA).text
    await cb(env, USTA, "q:ok")
    request = env.store.get_request(1)
    assert request.photo_file_id == "foto"
    assert request.query.photo_kind == kind and request.query.oem_codes == ([code] if code else [])


@pytest.mark.parametrize(("kind", "parts", "first_category"), [
    ("arac_tamami", ["Ön far", "Yan ayna", "Ön tampon", "Ön fren balatası", "Ön amortisör", "Polen filtresi"],
     "Aydınlatma"),
    ("hasarli_arac", ["Ön tampon", "Sağ far"], "Kaporta / Cam / Ayna"),
    ("parca_grubu", ["Alternatör", "Motor radyatörü"], "Elektrik / Elektronik"),
    ("gosterge_uyari", ["Lambda sensörü", "EGR valfi", "Ateşleme bobini"], "Egzoz / Emisyon"),
])
async def test_photo_choices_keep_vehicle_and_need_no_second_ai_call(env, kind, parts, first_category):
    env.store.enable_demo(USTA, USTA, "Usta")
    warning = "Motor arıza ışığı, motor yönetim sisteminde bir sorun algılandığını gösterir."
    env.bot.ai.result = PartQuery(
        part_name="", vehicle_brand="Volkswagen", vehicle_model="Passat", vehicle_chassis="B8",
        vehicle_year="2015–2019", photo_kind=kind,
        candidates=[] if kind == "arac_tamami" else [
            PartCandidate(part_name=part, category=first_category if i == 0 else "Diğer")
            for i, part in enumerate(parts)
        ],
        warning_explanation=warning if kind == "gosterge_uyari" else "",
    )
    await photo(env)
    card = env.world.last(USTA)
    assert [label for label, _ in choices(env)] == parts
    assert "Volkswagen Passat B8 2015–2019" in card.text
    if kind == "arac_tamami":
        assert "Bu araçtan hangi parçayı arıyorsun?" in card.text
    if kind == "gosterge_uyari":
        assert warning in card.text
    assert all(not data.startswith("q:ok:") for _, data in card.buttons())
    pick = choices(env)[0][1]
    draft = pick.split(":")[2]
    await cb(env, USTA, f"q:ok:{draft}")
    await cb(env, USTA, f"q:pick:{draft}:99")
    assert env.store.get_request(1) is None
    await cb(env, USTA, pick)
    assert env.bot.ai.calls == 1
    assert "Bunu mu arıyorsun?" in env.world.last(USTA).text
    assert parts[0] in env.world.last(USTA).text
    await cb(env, USTA, pick)
    assert "Bu kart eski" in env.world.callback_answers[USTA][-1]
    await cb(env, USTA, "q:ok")
    query = env.store.get_request(1).query
    assert (query.part_name, query.category) == (parts[0], first_category)
    assert query.vehicle_brand == "Volkswagen" and query.vehicle_model == "Passat"
    assert query.vehicle_chassis == "B8" and query.vehicle_year == "2015–2019"
    assert env.bot.ai.calls == 1


async def test_unrelated_photo_retires_previous_draft_without_request(env):
    env.store.enable_demo(USTA, USTA, "Usta")
    await text(env, USTA, "Passat EGR valfi")
    old_confirm = next(data for _, data in env.world.last(USTA).buttons() if data.startswith("q:ok:"))
    env.bot.ai.result = PartQuery(part_name="", vehicle_brand="Bilinmiyor", photo_kind="arac_degil")
    await photo(env)
    assert "Bu bir araç parçası gibi görünmüyor" in env.world.last(USTA).text
    assert env.world.last(USTA).buttons() == []
    assert "pending" not in env.world.ctx(USTA).user_data
    await cb(env, USTA, old_confirm)
    assert "Bu kart eski" in env.world.callback_answers[USTA][-1]
    assert env.store.get_request(1) is None and env.bot.ai.calls == 2


async def test_unclear_text_offers_candidates_and_selects_second_part(env):
    env.store.enable_demo(USTA, USTA, "Usta")
    await text(env, USTA, "passat ön taraf ses yapıyor")
    assert [label for label, _ in choices(env)] == ["Z rotu", "Rotil"]
    old_pick = choices(env)[1][1]
    await text(env, USTA, "passat ön taraf ses yapıyor")
    await cb(env, USTA, old_pick)
    assert "Bu kart eski" in env.world.callback_answers[USTA][-1]
    await cb(env, USTA, choices(env)[1][1])
    await cb(env, USTA, "q:ok")
    query = env.store.get_request(1).query
    assert (query.part_name, query.category, query.vehicle_model) == ("Rotil", "Süspansiyon / Direksiyon", "Passat")
    assert env.bot.ai.calls == 2


async def test_warning_without_candidates_explains_light_without_allowing_request(env):
    env.store.enable_demo(USTA, USTA, "Usta")
    env.bot.ai.result = PartQuery(part_name="", vehicle_brand="Bilinmiyor", photo_kind="gosterge_uyari",
                                 warning_explanation="Servis hatırlatması.", confidence="düşük")
    await photo(env)
    card = env.world.last(USTA)
    assert "Servis hatırlatması." in card.text
    assert all(not data.startswith(("q:ok:", "q:pick:")) for _, data in card.buttons())
    assert env.store.get_request(1) is None


async def test_vehicle_only_text_offers_common_parts(env):
    env.store.enable_demo(USTA, USTA, "Usta")
    env.bot.ai.result = PartQuery(part_name="", vehicle_brand="Volkswagen", vehicle_model="Passat")
    await text(env, USTA, "passat")
    assert [label for label, _ in choices(env)][:2] == ["Ön far", "Yan ayna"]
