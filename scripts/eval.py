"""Parça tanıma doğruluğunu ölçer (gerçek yapay zekâ çağrısı yapar; ücretlidir).

    python scripts/eval.py                 # data/eval_cases.jsonl
    python scripts/eval.py --limit 5

Fotoğraflı vaka eklemek için resmi data/eval_photos/ altına koyup satıra "photo": "dosya.jpg" yazın.
Sonuçlar data/eval_results.jsonl dosyasına yazılır; sözlükte (varmi/glossary.py) eksik söylenişleri bulmak için kullanın.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from varmi.ai import AIError, ClaudePartAI  # noqa: E402
from varmi.ai_openai import OpenAIPartAI  # noqa: E402
from varmi.config import Settings  # noqa: E402
from varmi.models import fold, normalize_oem  # noqa: E402


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cases", type=Path, default=ROOT / "data" / "eval_cases.jsonl")
    p.add_argument("--limit", type=int, default=0)
    args = p.parse_args()
    s = Settings()
    ai = OpenAIPartAI(s.openai_model, s.openai_effort) if s.ai_provider == "openai" else ClaudePartAI(s.model, s.effort)
    print(f"Sağlayıcı: {s.ai_provider} / {s.openai_model if s.ai_provider == 'openai' else s.model}")
    cases = [json.loads(line) for line in args.cases.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit:
        cases = cases[: args.limit]
    score = {"kategori": 0, "parça": 0, "marka": 0, "kod": 0, "kod_toplam": 0, "hata": 0}
    results = []
    for case in cases:
        image, mt = None, "image/jpeg"
        if case.get("photo"):
            path = ROOT / "data" / "eval_photos" / case["photo"]
            image, mt = path.read_bytes(), mimetypes.guess_type(path.name)[0] or "image/jpeg"
        try:
            q = await ai.identify(image=image, media_type=mt, text=case.get("text"))
        except AIError as exc:
            score["hata"] += 1
            print(f"✗ HATA  {case.get('text') or case.get('photo')}: {exc}")
            continue
        cat_ok = q.category == case["category"]
        part_ok = any(fold(k) in fold(q.part_name) for k in case["part_any"])
        brand_ok = not case.get("brand") or q.vehicle_brand == case["brand"]
        score["kategori"] += cat_ok
        score["parça"] += part_ok
        score["marka"] += brand_ok
        if case.get("oem"):
            score["kod_toplam"] += 1
            score["kod"] += normalize_oem(case["oem"]) in {normalize_oem(c) for c in q.oem_codes}
        mark = "✓" if cat_ok and part_ok and brand_ok else "✗"
        print(f"{mark} {case.get('text') or case.get('photo')!s:45} → {q.part_name} | {q.category} | "
              f"{q.vehicle_brand} {q.vehicle_model} | güven: {q.confidence}")
        results.append({"case": case, "got": q.model_dump(), "ok": mark == "✓"})
    n = len(cases)
    print(f"\nKategori: {score['kategori']}/{n} · Parça adı: {score['parça']}/{n} · Marka: {score['marka']}/{n}"
          + (f" · Parça no: {score['kod']}/{score['kod_toplam']}" if score["kod_toplam"] else "")
          + (f" · Hata: {score['hata']}" if score["hata"] else ""))
    out = ROOT / "data" / "eval_results.jsonl"
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in results), encoding="utf-8")
    print(f"Ayrıntılar: {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
