"""İl bazında bilinen ilçe ve sanayi siteleri: kayıtta yazım hatalarını yakalamak için."""
from __future__ import annotations

import difflib

from .models import fold

# Kayıtta düğme olarak gösterilen başlıca sanayi bölgeleri
SANAYI_SITES: dict[str, list[str]] = {
    "İstanbul": ["İkitelli", "Maslak", "Seyrantepe", "Dudullu", "Ümraniye", "Kurtköy", "Topkapı",
                 "Bayrampaşa", "Hadımköy", "Esenyurt", "Tuzla", "Kartal"],
    "Ankara": ["Şaşmaz", "Ostim", "İvedik"],
}

DISTRICTS: dict[str, list[str]] = {
    "İstanbul": [
        "Adalar", "Arnavutköy", "Ataşehir", "Avcılar", "Bağcılar", "Bahçelievler", "Bakırköy", "Başakşehir",
        "Bayrampaşa", "Beşiktaş", "Beykoz", "Beylikdüzü", "Beyoğlu", "Büyükçekmece", "Çatalca", "Çekmeköy",
        "Esenler", "Esenyurt", "Eyüpsultan", "Fatih", "Gaziosmanpaşa", "Güngören", "Kadıköy", "Kağıthane",
        "Kartal", "Küçükçekmece", "Maltepe", "Pendik", "Sancaktepe", "Sarıyer", "Silivri", "Sultanbeyli",
        "Sultangazi", "Şile", "Şişli", "Tuzla", "Ümraniye", "Üsküdar", "Zeytinburnu",
    ],
    "Ankara": [
        "Akyurt", "Altındağ", "Ayaş", "Bala", "Beypazarı", "Çamlıdere", "Çankaya", "Çubuk", "Elmadağ",
        "Etimesgut", "Evren", "Gölbaşı", "Güdül", "Haymana", "Kahramankazan", "Kalecik", "Keçiören",
        "Kızılcahamam", "Mamak", "Nallıhan", "Polatlı", "Pursaklar", "Sincan", "Şereflikoçhisar", "Yenimahalle",
    ],
}

_FILLER = {"oto", "sanayi", "sanayii", "sitesi", "site", "osb", "bolgesi", "organize", "ve", "mahallesi", "mah"}


def known_places(city: str) -> list[str]:
    names = SANAYI_SITES.get(city, []) + DISTRICTS.get(city, [])
    return list(dict.fromkeys(names))


def _words(text: str) -> list[str]:
    return [w for w in fold(text).replace(",", " ").replace("/", " ").split() if w not in _FILLER]


def check_place(city: str, text: str) -> tuple[str, str | None]:
    """('ok', kanonik_ad): tanındı · ('ok', None): bu il için liste yok · ('suggest', ad): yazım hatası olabilir ·
    ('unknown', None): listede yakın bir ad yok."""
    places = known_places(city)
    if not places:
        return "ok", None
    words = _words(text)
    if not words:
        return "unknown", None
    folded = {fold(p): p for p in places}
    for w in words:
        if w in folded:
            return "ok", folded[w]  # tanınan ad: herkes için aynı yazımla saklanır
    best, best_score = None, 0.0
    for w in words:
        for key, name in folded.items():
            score = difflib.SequenceMatcher(None, w, key).ratio()
            if score > best_score:
                best, best_score = name, score
    if best and best_score >= 0.7:
        return "suggest", best
    return "unknown", None
