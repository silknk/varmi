"""Fiyat analizi: bir teklifi aynı talebin diğer teklifleri, geçmiş teklifler ve
(varsa) elle toplanmış piyasa referanslarıyla karşılaştırır.

Veri kaynağı her zaman mesajda belirtilir; böylece usta fiyatın neye göre
"uygun" denildiğini görür.
"""
from __future__ import annotations

import csv
import html
import logging
import statistics
from dataclasses import dataclass
from pathlib import Path

from .models import normalize_oem

log = logging.getLogger(__name__)


def tl(amount: float) -> str:
    return f"{amount:,.0f} TL".replace(",", ".")


@dataclass
class PriceRef:
    low: int
    high: int
    source: str


class PriceRefs:
    """data/price_refs.csv: part_key_or_oem,low,high,source

    Ekip tarafından gerçek kaynaklardan toplanan referans fiyatlar. Dosya
    yoksa ya da boşsa analiz yalnızca tekliflere dayanır.
    """

    def __init__(self, path: Path | None = None):
        self.refs: dict[str, PriceRef] = {}
        if path and path.exists():
            with path.open(encoding="utf-8") as f:
                for row in csv.DictReader(r for r in f if not r.lstrip().startswith("#")):
                    try:
                        key = row["key"].strip()
                        if not key.startswith(("oem:", "ad:")):
                            key = "oem:" + normalize_oem(key)
                        self.refs[key] = PriceRef(int(row["low"]), int(row["high"]), (row.get("source") or "").strip()[:40])
                    except (KeyError, ValueError, TypeError, AttributeError):
                        log.warning("price_refs.csv satırı atlandı: %s", row)

    def get(self, key: str) -> PriceRef | None:
        return self.refs.get(key)


def insight(price: int, *, peers: list[int], history: list[int], ref: PriceRef | None) -> str:
    """Tek bir teklif için ustaya gösterilecek kısa fiyat yorumu."""
    lines = []
    pool = history + peers
    if len(pool) >= 2:
        med = statistics.median(pool)
        diff = (price - med) / med * 100
        mark = "✅" if diff <= -5 else ("⚠️" if diff >= 15 else "➖")
        direction = "altında" if diff < 0 else "üstünde"
        lines.append(f"📊 {len(pool)} teklifin ortası {tl(med)} · bu teklif %{abs(diff):.0f} {direction} {mark}")
    if ref:
        if price < ref.low:
            verdict = "aralığın altında ✅"
        elif price > ref.high:
            verdict = "aralığın üstünde ⚠️"
        else:
            verdict = "aralık içinde ➖"
        src = f" ({html.escape(ref.source)})" if ref.source else ""
        lines.append(f"🏷️ Piyasa referansı{src}: {tl(ref.low)}–{tl(ref.high)} · {verdict}")
    if not lines:
        lines.append("📊 Bu parça için henüz karşılaştırma verisi yok; teklif geldikçe oluşacak.")
    return "\n".join(lines)
