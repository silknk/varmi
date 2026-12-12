from pathlib import Path

from varmi.models import PartQuery, fold, part_key
from varmi.pricing import PriceRef, PriceRefs, insight, tl


def test_part_key_prefers_oem():
    q = PartQuery(part_name="EGR valfi", vehicle_brand="Volkswagen", oem_codes=["03L 131 501"])
    assert part_key(q) == "oem:03L131501"


def test_part_key_folds_turkish():
    q = PartQuery(part_name="Ön Fren Balatası", vehicle_brand="Fiat", vehicle_model="Doblò")
    assert part_key(q) == "ad:fiat|doblo|on fren balatasi"
    assert fold("İŞÇİ ığ") == "isci ig"


def test_tl_format():
    assert tl(4200) == "4.200 TL"


def test_insight_compares_with_pool_and_ref():
    text = insight(3800, peers=[4200], history=[4400, 4000], ref=PriceRef(4000, 4600, "elle toplandı"))
    assert "%10 altında" in text and "aralığın altında" in text


def test_insight_without_data():
    assert "henüz karşılaştırma verisi yok" in insight(1000, peers=[], history=[], ref=None)


def test_price_refs_csv(tmp_path: Path):
    p = tmp_path / "refs.csv"
    p.write_text("# yorum\nkey,low,high,source\n03L 131 501,3500,4800,test\n", encoding="utf-8")
    refs = PriceRefs(p)
    assert refs.get("oem:03L131501").high == 4800


def test_parse_price():
    from varmi.bot import parse_price
    assert parse_price("4200") == 4200
    assert parse_price("4.200 TL") == 4200
    assert parse_price("4 200") == 4200
    assert parse_price("₺1.250.000") == 1250000
    for bad in ["-4200", "4,200", "42,50", "dört bin", "0", "", "4.20"]:
        assert parse_price(bad) is None, bad


def test_check_place_catches_typos():
    from varmi.locations import check_place
    assert check_place("İstanbul", "İkitelli Oto Sanayi") == ("ok", "İkitelli")
    assert check_place("İstanbul", "ikitelli") == ("ok", "İkitelli")
    assert check_place("İstanbul", "Ikiyelli") == ("suggest", "İkitelli")
    assert check_place("İstanbul", "Bayrampasa sanayi") == ("ok", "Bayrampaşa")
    assert check_place("İstanbul", "xyzqw") == ("unknown", None)
    assert check_place("Trabzon", "Değirmendere") == ("ok", None)   # liste olmayan ilde serbest
