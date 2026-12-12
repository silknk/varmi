"""Paylaşılan veri modelleri ve sabitler."""
from __future__ import annotations

import re
import unicodedata
from typing import Literal, get_args

from pydantic import BaseModel, Field

CITIES = ["İstanbul", "Ankara", "İzmir", "Bursa", "Kocaeli", "Antalya", "Konya", "Adana", "Gaziantep"]
REQUEST_SCOPES = {"city": "📍 Sadece ilimde", "national": "🇹🇷 Tüm Türkiye (kargo olur)"}

# Parçacıların seçtiği uzmanlık markaları. Sıra, Telegram düğmelerinin sırasıdır.
BRANDS: list[str] = [
    "Volkswagen", "Audi", "Skoda", "Seat", "BMW", "Mercedes-Benz", "Opel",
    "Ford", "Renault", "Dacia", "Fiat", "Peugeot", "Citroen", "Toyota",
    "Hyundai", "Kia", "Honda", "Nissan", "Volvo", "Diğer",
]
ALL_BRANDS = "HEPSI"
UNKNOWN_BRAND = "Bilinmiyor"

# Dükkânların uzmanlık kategorileri; yapay zekâ her parçayı bunlardan birine koyar.
CATEGORIES: list[str] = [
    "Motor", "Şanzıman / Debriyaj", "Fren", "Süspansiyon / Direksiyon",
    "Elektrik / Elektronik", "Yakıt / Enjeksiyon / Turbo", "Soğutma / Klima",
    "Egzoz / Emisyon", "Filtre / Bakım", "Kaporta / Cam / Ayna", "Aydınlatma",
    "Lastik / Jant", "İç Aksam", "Diğer",
]
ALL_CATEGORIES = "HEPSI"

CONDITIONS = {"orijinal": "Orijinal", "cikma": "Çıkma", "muadil": "Muadil"}

PhotoKind = Literal["tek_parca", "parca_grubu", "arac_tamami", "hasarli_arac", "etiket_numara",
                    "gosterge_uyari", "arac_degil"]
PHOTO_KINDS = list(get_args(PhotoKind))


class PartCandidate(BaseModel):
    part_name: str
    category: str


class PartQuery(BaseModel):
    """Yapay zekânın fotoğraf/metinden çıkardığı parça bilgisi."""

    part_name: str = Field(description="Parçanın sanayide kullanılan Türkçe adı")
    category: str = "Diğer"
    vehicle_brand: str
    vehicle_model: str = ""
    vehicle_chassis: str = ""
    vehicle_year: str = ""
    engine: str = ""
    oem_codes: list[str] = Field(default_factory=list)
    confidence: str = "orta"  # yüksek | orta | düşük
    missing_info_question: str = ""
    photo_kind: PhotoKind = "tek_parca"
    candidates: list[PartCandidate] = Field(default_factory=list, max_length=4)
    warning_explanation: str = ""

    def vehicle_label(self) -> str:
        return " ".join(x for x in (self.vehicle_brand if self.vehicle_brand != UNKNOWN_BRAND else "",
                                   self.vehicle_model, self.vehicle_chassis, self.vehicle_year, self.engine) if x)

    def summary_lines(self) -> list[str]:
        vehicle = self.vehicle_label()
        lines = [f"🔩 Parça: {self.part_name}", f"🗂️ Kategori: {self.category}"]
        if vehicle:
            lines.append(f"🚗 Araç: {vehicle}")
        if self.oem_codes:
            lines.append(f"🏷️ Kod: {', '.join(self.oem_codes)}")
        return lines


def fold(text: str) -> str:
    """Türkçe karakterleri sadeleştirip küçük harfe çevirir: eşleştirme için."""
    text = text.replace("ı", "i").replace("İ", "i")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def normalize_oem(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", code.upper())


def part_key(query: PartQuery) -> str:
    """Aynı parçanın farklı taleplerini eşleştirmek için anahtar."""
    codes = [normalize_oem(c) for c in query.oem_codes if normalize_oem(c)]
    if codes:
        return "oem:" + codes[0]
    return "ad:" + "|".join([fold(query.vehicle_brand), fold(query.vehicle_model), fold(query.part_name)])
