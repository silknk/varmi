<p align="center"><img src="demo/logo.jpg" width="420" alt="VarMı? logosu"></p>

# VarMı? — Sor, sanayi cevap versin

**SustAInable** · İstanbul Üniversitesi-Cerrahpaşa · COSMOPOL Hackathon 2026

Habibullah Abdullayev · Zeynep Döke · Yunus Bulut · Zilan Turan

| | |
|---|---|
| Canlı bot (jüri demosu) | [t.me/SizdeVarmi_bot?start=demo](https://t.me/SizdeVarmi_bot?start=demo) |
| Sunum | [PDF (Google Drive)](https://drive.google.com/file/d/1uR-wONsqhO3GaX5KokDNkd_1hCQufa5c/view) · [PDF](sunum/VarMi_Final_Pitch.pdf) · [PPTX](sunum/VarMi_Final_Pitch.pptx) |
| Tanıtım videosu | [demo/VarMi_tanitim.mp4](demo/VarMi_tanitim.mp4) |

**Problem:** Sanayide usta bir parça için tek tek parçacı arıyor ya da kalabalık gruplara yazıyor; araç bekliyor, müşteri kaçıyor.
**Çözüm:** Usta Telegram'a fotoğraf ya da ses gönderir, yapay zekâ parçayı ve OEM kodunu tanır, talep o kategorideki bölge parçacılarına "Sende var mı?" diye aynı anda gider. Stok girişi yok.
**İş modeli:** B2B, sorgu bazlı abonelik. Parçacı ücretsiz cevaplar, usta sorgu paketi alır.
**Saha:** Maslak–Ayazağa sanayisinden 9 işletmeden destek mektubu.

---

## Teknik dokümantasyon

Usta, aradığı parçanın fotoğrafını Telegram botuna atar. Bot parçayı yapay zekâ ile tanır
(parça adı, kategori, marka/model, etiketteki parça numarası), o **kategoriye ve markaya bakan
dükkânlara** aynı anda sorar. Parçacılar tek dokunuşla **Var / Yok / Takas** der. Teklifler
fiyat karşılaştırmasıyla ustaya gelir; usta seçince iki tarafın iletişim bilgisi paylaşılır.
Stok girişi yoktur: sistem talep üzerinden çalışır, ERP/CRM değildir.

## Akış

1. **Kayıt** (`/start`): rol (usta / parçacı / ikisi) → dükkân adı → il → ilçe / sanayi sitesi →
   parçacıysa **markalar** ve **kategoriler** → telefon (isteğe bağlı).
2. **Talep**: fotoğraf ya da yazı → yapay zekâ parçayı tanır → usta onaylar ya da düzeltir.
3. **Dağıtım**: önce elinde bu parça kayıtlı olanlar (parça numarası eşleşmesi ya da yapay
   zekânın kayıtlı fazla parçalarla yaptığı eşleştirme), sonra kategori ve markaya uyan parçacılar.
4. **Teklif**: Var → fiyat → durum (orijinal/çıkma/muadil). Teklif anında ustaya düşer;
   aynı talebin diğer teklifleri, geçmiş teklifler ve `data/price_refs.csv` ile karşılaştırılır.
5. **Özet**: `OFFER_WINDOW_MINUTES` sonra ucuzdan pahalıya sıralı özet.
6. **Seçim**: iletişim bilgileri karşılıklı paylaşılır, diğer teklif verenlere bilgi gider.
7. **Takip**: `FOLLOWUP_HOURS` sonra "parça geldi mi?" → parçacının güven puanı.
8. **Fazla parça** (`/fazla`): parçacı atıl parçasının fotoğrafını kaydeder; biri ararsa ilk ona sorulur.

Komutlar: `/taleplerim`, `/fazla`, `/fazlalarim`, `/profil`, `/demo`, `/demo_kapat`, `/davet`,
`/iptal`, `/sil` (KVKK: verileri siler). Komutlar botla özel sohbette çalışır.

## Konum ve adil dağıtım

Onay kartında **Sadece ilimde** varsayılandır. **Tüm Türkiye (kargo olur)** seçeneğiyle diğer iller de
dağıtıma katılır. Eşleşme önceliği aynı ilçe veya sanayi sitesi, aynı il ve diğer iller şeklindedir.
Her konum grubunda son 24 saatte daha az talep alan dükkânlar önce gelir. Son 7 günde kaydolanlar
ve yanıt oranı sıralamayı küçük ölçüde etkiler. `SELLER_DAILY_CAP` (40) parçacı başına 24 saatlik
sınırdır. Kayıtlı fazla parçadaki kesin eşleşmeler bu sınırdan muaftır. Gerçek talepler en fazla
`MAX_RECIPIENTS` (25) dükkâna gider. Eski profillerin serbest konum metni korunur. İl filtresine
katılmak için `/profil` üzerinden il ve ilçe bilgilerini güncelleyin.

## Fiyat ve talep süresi

**Fiyat tavanı** isteğe bağlıdır. Parçacı, tavana uyan bir fiyat yazabilir veya takas önerebilir.
Bir satış teklifi diğer satış teklifleri ve geçmiş satış tekliflerindeki medyanın %30'dan fazla
üstündeyse özette **piyasanın üstünde** etiketiyle satışların sonuna taşınır. Aynı dükkân bir talebe
bir teklif verebilir. Seçim yapılmayan açık talepler `REQUEST_TTL_HOURS` (48) sonunda kapanır ve
usta bir kez bilgilendirilir.

## Jüri demosu ve yönetim

Jüri üyesi kendi Telegram hesabından `/demo` yazarak başlayabilir. Bir fotoğraf veya parça adı gönderip
talebi onaylayınca üç örnek dükkândan 5–20 saniye içinde en az iki teklif gelir. Seçim ekranında iletişim
yerine demo açıklaması çıkar ve teslimat sorusu bir dakika sonra gelir. Demo talepleri gerçek dükkânlara
dağıtılmaz. Parça tanıma yine gerçek yapay zekâyla çalışır ve olağan bütçe ile saatlik kullanım sınırına
tabidir. `/demo_kapat` normal moda döndürür. İlk kaydını demoda yapanlar `/profil` üzerinden gerçek
dükkân bilgilerini girebilir.

`/davet` kişisel referans bağlantısı oluşturur. `ADMIN_IDS` içindeki yöneticiler `/kullanicilar` ile son
30 hesabı görebilir, `/engelle <id>` ile bir hesabı askıya alabilir ve `/ac <id>` ile yeniden açabilir.
`/istatistik` gerçek kullanım ile demo talep sayısını ayrı gösterir.

## Parça tanıma nasıl güçleniyor

- **Sanayi sözlüğü** (`varmi/glossary.py`): "baskı balata", "devirdaim", "şarj dinamosu", "z rotu" gibi söyleyişler
  standart parça adına çevrilir; böylece farklı söylenen aynı parça aynı talepte buluşur. Sahada duyulan yeni
  söyleyişleri buraya ekleyin.
- **Ustalardan öğrenme**: usta "✏️ Düzelt" deyip onayladığında ilk tahmin ve doğrusu kaydedilir; son düzeltmeler
  sonraki her tanımada yapay zekâya örnek olarak verilir. `/istatistik` "öğrenilen düzeltme" sayısını gösterir.
- **Birden çok fotoğraf**: "📷 Fotoğraf ekle" ile parçanın etiketi ya da başka açısı eklenir, hepsi birlikte okunur.
  Güven düşükse ve parça numarası okunamadıysa bot etiket fotoğrafı ister.
- **Doğruluk ölçümü**: `python scripts/eval.py` 25 gerçekçi talebi (12 kategori) yapay zekâya sorar; kategori,
  parça adı, marka ve parça numarası doğruluğunu verir. Fotoğraflı vakalar için resimleri `data/eval_photos/`
  altına koyup `data/eval_cases.jsonl`'a satır ekleyin. Sözlüğü değiştirdikten sonra tekrar çalıştırıp
  doğruluğun arttığını görün.

## Kurulum (kendi bilgisayarında, 5 dakika)

1. Telegram'da **@BotFather** → `/newbot` → bot adını ver → verdiği anahtarı kopyala.
2. Python 3.11+ kurulu olsun. Proje klasöründe:

   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   copy .env.example .env
   ```

3. `.env` dosyasını aç: `TELEGRAM_BOT_TOKEN`, `OPENAI_API_KEY` (ya da `ANTHROPIC_API_KEY`) ve `ADMIN_IDS` alanlarını doldur.
4. Yapay zekâ bağlantısını dene: `python scripts/ai_check.py "2015 Passat 1.6 TDI EGR valfi"`
5. Botu başlat: `python -m varmi`

Bilgisayar uykuya geçerse bot durur. Jüri günü için sunucuya almak daha güvenli.

## Sunucuya alma (Railway / Render / VPS)

- Proje bir `Dockerfile` içerir. Railway'de: New Project → bu klasörü GitHub'dan ya da `railway up` ile yükle.
- Ortam değişkenlerini `.env.example`'daki gibi panelden gir (`.env` dosyasını yükleme).
- **`/app/data` klasörüne kalıcı disk (volume) bağla**; yoksa yeniden başlatmada kayıtlar silinir.
- Bot "polling" ile çalışır: alan adı, port, webhook gerekmez. Aynı anahtarla **tek kopya** çalıştır.

## Test

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
```

Testler gerçek Telegram'a ve yapay zekâya bağlanmadan kayıt, konuma göre dağıtım, günlük sınır,
fiyat tavanı ve özeti, süre dolumu, demo teklifleri, seçim ve takip, engelleme, davet, veri silme
ve eski SQLite dosyasının göçünü sınar.

## Yapı

| Dosya | Görev |
|---|---|
| `varmi/bot.py` | Telegram arayüzü ve akışlar |
| `varmi/store.py` | SQLite veri katmanı ve iş kuralları (kanaldan bağımsız; WhatsApp eklenebilir) |
| `varmi/ai.py` | Claude ile parça tanıma ve kayıtlı parçalarla eşleştirme; ortak istem ve şema |
| `varmi/ai_openai.py` | Aynı işin OpenAI sürümü (`AI_PROVIDER=openai`) |
| `varmi/pricing.py` | Fiyat karşılaştırması |
| `varmi/demo_prices.py` | Demo tekliflerinin parça ve kategori bazındaki örnek fiyat aralıkları |
| `varmi/models.py` | Markalar, kategoriler, parça modeli |
| `varmi/config.py` | Ortam değişkenleri |

OpenAI metin ve eşleştirme için `OPENAI_MODEL` (varsayılan `gpt-5.4-mini`), fotoğraf için
`OPENAI_VISION_MODEL` (varsayılan `gpt-5.4`) kullanır. Bütçe kaydında her çağrının model tarifesi
uygulanır. Araç, hasar, motor bölmesi veya gösterge fotoğraflarında gösterilen parça adayları düğmelerden
seçilebilir. Açıkça adlandırılmamış yazılı parça taleplerinde de adaylar gösterilir.

OpenAI ve Claude (`claude-opus-5-5`) yapılandırılmış JSON çıktısı kullanır. Claude güvenlik nedeniyle bir
isteği reddederse sunucu tarafı yedek model devreye girer (`fallbacks="default"`).
