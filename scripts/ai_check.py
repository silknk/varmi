"""Claude bağlantısını gerçek bir çağrıyla dener.

Kullanım:
    python scripts/ai_check.py "2015 Passat 1.6 TDI EGR valfi lazım"
    python scripts/ai_check.py --foto parca.jpg
"""
from __future__ import annotations

import argparse
import asyncio
import mimetypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from varmi.ai import AIError, ClaudePartAI  # noqa: E402
from varmi.ai_openai import OpenAIPartAI  # noqa: E402
from varmi.config import Settings  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("metin", nargs="?", default="2015 Passat 1.6 TDI EGR valfi lazım")
    parser.add_argument("--foto", type=Path)
    args = parser.parse_args()
    s = Settings()
    if s.ai_provider == "openai":
        ai = OpenAIPartAI(s.openai_model, s.openai_effort)
        print("Sağlayıcı: OpenAI /", s.openai_model)
    else:
        ai = ClaudePartAI(s.model, s.effort)
        print("Sağlayıcı: Claude /", s.model)
    image = args.foto.read_bytes() if args.foto else None
    media = (mimetypes.guess_type(args.foto.name)[0] or "image/jpeg") if args.foto else "image/jpeg"
    try:
        query = await ai.identify(image=image, media_type=media, text=None if args.foto else args.metin)
    except AIError as exc:
        print("HATA:", exc, "(ayrıntı için yukarıdaki log satırlarına bakın)")
        return 1
    print("\n".join(query.summary_lines()))
    print("Güven:", query.confidence, "| Eksik bilgi sorusu:", query.missing_info_question or "-")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
