"""Demo teklifleri için parça başına örnek TL aralıkları."""
from __future__ import annotations

from .models import PartQuery, fold

CATEGORY_RANGES = {
    "Motor": (1800, 8500),
    "Şanzıman / Debriyaj": (2500, 9500),
    "Fren": (700, 4500),
    "Süspansiyon / Direksiyon": (900, 6500),
    "Elektrik / Elektronik": (600, 6500),
    "Yakıt / Enjeksiyon / Turbo": (2000, 11000),
    "Soğutma / Klima": (1100, 7000),
    "Egzoz / Emisyon": (1500, 8500),
    "Filtre / Bakım": (250, 1500),
    "Kaporta / Cam / Ayna": (1000, 8500),
    "Aydınlatma": (600, 5500),
    "Lastik / Jant": (1500, 5500),
    "İç Aksam": (350, 4000),
    "Diğer": (500, 3500),
}

# Aynı kelime birden çok parça adında geçiyorsa daha özel ad önce gelir.
PART_RANGES = {
    "Motor": {"silindir kapak contası": (900, 3800), "EGR valfi": (1600, 7500), "triger seti": (1800, 6800)},
    "Şanzıman / Debriyaj": {
        "şanzıman takozu": (900, 4200), "şanzıman beyni": (6500, 26000),
        "şanzıman": (15000, 60000), "vites kutusu": (15000, 60000), "baskı balata": (2500, 10500),
        "debriyaj seti": (2500, 10500),
    },
    "Fren": {
        "balata aşınma sensörü": (300, 1500), "balata": (600, 2500), "fren balatası": (600, 2500),
        "fren diski": (1000, 4200), "ABS sensörü": (500, 2600), "ABS beyni": (4000, 16000),
    },
    "Süspansiyon / Direksiyon": {
        "amortisör toz körüğü": (350, 1400), "amortisör takozu": (600, 2300),
        "amortisör": (1600, 6500), "rot başı": (450, 1800),
    },
    "Elektrik / Elektronik": {"alternatör": (2800, 12500), "marş motoru": (2300, 9000), "bobin": (650, 2900)},
    "Yakıt / Enjeksiyon / Turbo": {
        "turbo hortumu": (750, 3800), "turbo aktüatörü": (2300, 9500),
        "turbo": (8500, 32000), "enjektör": (2200, 12500),
    },
    "Soğutma / Klima": {"klima kompresörü": (4800, 18000), "radyatör": (1700, 6500)},
    "Egzoz / Emisyon": {"DPF": (4800, 23000), "lambda sensörü": (950, 4400)},
    "Filtre / Bakım": {"filtre seti": (650, 2700), "yağ filtresi": (200, 850)},
    "Kaporta / Cam / Ayna": {"tampon": (2400, 9500), "ayna camı": (350, 1800), "yan ayna": (1200, 6500)},
    "Aydınlatma": {
        "far beyni": (1000, 6200), "far ampulü": (200, 2300), "far ayar motoru": (500, 2600),
        "far merceği": (600, 3000), "far camı": (500, 2300), "stop lambası": (900, 5500),
        "sis farı": (650, 3300), "gündüz farı": (800, 4200), "far": (1500, 9000),
    },
    "Lastik / Jant": {"lastik basınç sensörü": (600, 2500), "lastik sibobu": (80, 300), "lastik": (1300, 7500)},
    "İç Aksam": {"gösterge paneli": (2300, 11500), "tavan döşemesi": (1300, 5500)},
}


def demo_price_range(query: PartQuery) -> tuple[int, int]:
    part_name = f" {fold(query.part_name)} "
    for part, prices in PART_RANGES.get(query.category, {}).items():
        if f" {fold(part)} " in part_name:
            return prices
    return CATEGORY_RANGES.get(query.category, CATEGORY_RANGES["Diğer"])
