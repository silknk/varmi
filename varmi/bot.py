"""Telegram arayüzü. İş kuralları store.py'de, yapay zekâ ai.py'de."""
from __future__ import annotations

import html
import logging
import re
import secrets
from statistics import median

from telegram import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message,
                      ReplyKeyboardMarkup, ReplyKeyboardRemove, Update)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
                          filters)

from .ai import AIError, PartAI
from .config import Settings
from .demo_prices import demo_price_range
from .locations import SANAYI_SITES, check_place, known_places
from .models import (ALL_BRANDS, ALL_CATEGORIES, BRANDS, CATEGORIES, CITIES, CONDITIONS, REQUEST_SCOPES,
                     PartCandidate, PartQuery)
from .pricing import PriceRefs, insight, tl
from .store import SUSPENDED, Offer, Request, Store, StoreError, User

log = logging.getLogger(__name__)
H = ParseMode.HTML
e = html.escape

ROLES = {"usta": "🔧 Usta (parça arıyorum)", "parcaci": "📦 Parçacı (parça satıyorum)",
         "ikisi": "🔁 İkisi de"}
SKIP_PHONE = "Geç"
DEMO_WELCOME = ("🧪 Demo modu: talebin gerçek dükkânlara GİTMEZ; "
                "3 örnek demo dükkân sana otomatik teklif verir.")
DEMO_CONTACT = "🧪 Demo dükkân — gerçek kullanımda burada parçacının adı, konumu ve telefonu paylaşılır"
COMMON_VEHICLE_PARTS = [
    PartCandidate(part_name="Ön far", category="Aydınlatma"),
    PartCandidate(part_name="Yan ayna", category="Kaporta / Cam / Ayna"),
    PartCandidate(part_name="Ön tampon", category="Kaporta / Cam / Ayna"),
    PartCandidate(part_name="Ön fren balatası", category="Fren"),
    PartCandidate(part_name="Ön amortisör", category="Süspansiyon / Direksiyon"),
    PartCandidate(part_name="Polen filtresi", category="Filtre / Bakım"),
]
PHOTO_CHOICE_HEADS = {
    "arac_tamami": "Bu araçtan hangi parçayı arıyorsun?",
    "hasarli_arac": "Görünen hasarlı parçalardan hangisini arıyorsun?",
    "parca_grubu": "Görünen parçalardan hangisini arıyorsun?",
    "gosterge_uyari": "İlgili olabilecek parçalardan hangisini arıyorsun?",
}
PRIVACY = (
    "🔒 Dükkân adın, konumun ve (paylaşırsan) telefonun yalnızca eşleştirme için saklanır; telefonun sadece "
    "seçtiğin/seni seçen kişiye gösterilir. Fotoğraflar parçayı tanımak için yapay zekâyla işlenir. Silmek için /sil"
)

HELP = (
    "<b>VarMı? nasıl çalışır</b>\n\n"
    "🔧 <b>Parça arıyorsan:</b> fotoğrafını at ya da yaz (<i>\"2015 Passat EGR\"</i>). "
    "Dükkânlara ben sorarım, teklifler fiyat karşılaştırmasıyla gelir.\n"
    "📦 <b>Parçacıysan:</b> gelen taleplere tek dokunuşla Var / Yok / Takas de.\n\n"
    "🧪 Denemek için /demo (çıkış: /demo_kapat) · Komutlar: /taleplerim /fazla /profil /davet /sil"
)


def kb(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


def chunk(items: list, n: int) -> list[list]:
    return [items[i:i + n] for i in range(0, len(items), n)]


def parse_price(text: str) -> int | None:
    """'4200', '4.200', '4 200 TL', '₺4200' kabul edilir; eksi, kuruş ve belirsiz biçimler reddedilir."""
    m = re.fullmatch(r"\s*₺?\s*(\d{1,3}(?:[.\s]\d{3})+|\d+)\s*(?:tl|₺|lira)?\s*", text, flags=re.IGNORECASE)
    if not m:
        return None
    value = int(re.sub(r"\D", "", m.group(1)))
    return value if 0 < value < 10_000_000 else None


async def show_choice(cq, text: str) -> None:
    """Seçim kartını, yapılan seçimi gösterecek şekilde günceller (kullanıcı neyi seçtiğini görür)."""
    try:
        await cq.edit_message_text(text)
    except TelegramError:
        await clear_buttons(cq)
    except AttributeError:  # test sahtelerinde edit_message_text olmayabilir
        await clear_buttons(cq)


async def clear_buttons(cq) -> None:
    """Kart düğmelerini kaldırır; mesaj eskiyse/silinmişse akışı durdurmaz."""
    try:
        await cq.edit_message_reply_markup(None)
    except TelegramError:
        pass


def contact_html(user: User | None) -> str:
    if user is None:
        return "(bu dükkân hesabını silmiş)"
    parts = [f"<b>{e(user.business)}</b> · {e(user.location)}"]
    if user.phone:
        parts.append(f"📞 {e(user.phone)}")
    if user.username:
        parts.append(f"💬 @{e(user.username)}")
    else:
        parts.append(f'💬 <a href="tg://user?id={user.id}">Telegram\'dan yaz</a>')
    return "\n".join(parts)


class VarmiBot:
    def __init__(self, settings: Settings, store: Store, ai: PartAI, refs: PriceRefs):
        self.s = settings
        self.store = store
        self.ai = ai
        self.refs = refs

    # ================================================================ kurulum
    def register(self, app: Application) -> None:
        # Bot yalnızca birebir sohbette ve yeni mesajlarda çalışır (grup ya da düzenlenen mesaj işlenmez).
        private = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
        for names, fn in [("start", self.cmd_start), (["yardim", "help"], self.cmd_help),
                          ("fazla", self.cmd_surplus), ("fazlalarim", self.cmd_my_surplus),
                          ("taleplerim", self.cmd_my_requests), ("profil", self.cmd_profile),
                          ("iptal", self.cmd_cancel), ("sil", self.cmd_delete), ("istatistik", self.cmd_stats),
                          ("demo", self.cmd_demo), ("demo_kapat", self.cmd_demo_off), ("davet", self.cmd_invite),
                          ("kullanicilar", self.cmd_users), ("engelle", self.cmd_block), ("ac", self.cmd_unblock)]:
            app.add_handler(CommandHandler(names, fn, filters=private))
        app.add_handler(CallbackQueryHandler(self.on_callback))
        app.add_handler(MessageHandler(private & filters.CONTACT, self.on_contact))
        app.add_handler(MessageHandler(private & filters.PHOTO, self.on_photo))
        app.add_handler(MessageHandler(private & filters.Document.IMAGE, self.on_photo))
        app.add_handler(MessageHandler(private & (filters.VOICE | filters.AUDIO), self.on_voice))
        app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, self.on_text))
        app.add_error_handler(self.on_error)
        app.job_queue.run_repeating(self.tick, interval=5, first=5, name="tick")

    async def post_init(self, app: Application) -> None:
        await app.bot.set_my_commands([
            BotCommand("start", "Başla / kayıt ol"),
            BotCommand("taleplerim", "Açık parça taleplerim"),
            BotCommand("fazla", "Elimdeki fazla parçayı ekle"),
            BotCommand("fazlalarim", "Kayıtlı fazla parçalarım"),
            BotCommand("profil", "Dükkân bilgilerim"),
            BotCommand("demo", "Demo modunu aç"),
            BotCommand("demo_kapat", "Demo modunu kapat"),
            BotCommand("davet", "Parçacı arkadaşını davet et"),
            BotCommand("yardim", "Nasıl çalışır?"),
            BotCommand("iptal", "Yaptığım işlemi iptal et"),
            BotCommand("sil", "Bilgilerimi sil"),
        ])

    # =============================================================== komutlar
    async def cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        uid = update.effective_user.id
        if await self._is_suspended(update):
            return
        if len(ctx.args) == 1 and (ref := re.fullmatch(r"ref_([0-9]{1,19})", ctx.args[0])):
            self.store.save_referral(uid, int(ref[1]))
        if ctx.args == ["demo"]:  # jüri QR kodu: doğrudan demo modu
            await self.cmd_demo(update, ctx)
            return
        user = self.store.get_user(uid)
        ctx.user_data.clear()
        if user:
            await update.message.reply_text(
                f"Tekrar hoş geldin, <b>{e(user.business)}</b> 👋\n\n{HELP}", parse_mode=H,
                reply_markup=kb([[("✏️ Bilgilerimi güncelle", "prof:edit")]]))
            return
        await self._start_onboarding(update.message)

    async def _start_onboarding(self, message: Message) -> None:
        await message.reply_text(
            "👋 <b>VarMı?</b> — aradığın parçayı tek fotoğrafla sanayideki dükkânlara aynı anda sorar.\n"
            f"🧪 Sadece denemek için: /demo\n\n<i>{PRIVACY}</i>\n\n<b>Dükkânın ne iş yapıyor?</b>",
            parse_mode=H, reply_markup=kb([[(v, f"role:{k}")] for k, v in ROLES.items()]))

    async def cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(HELP, parse_mode=H)

    async def cmd_demo(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._is_suspended(update):
            return
        tg_user = update.effective_user
        self.store.enable_demo(tg_user.id, update.effective_chat.id, tg_user.full_name)
        ctx.user_data.clear()
        await update.message.reply_text(
            f"{DEMO_WELCOME}\n\nBir parça fotoğrafı gönder ya da aradığın parçayı yaz. "
            "Fotoğraflar parça tanıma için yapay zekâ ile işlenir. Çıkmak için /demo_kapat.",
            reply_markup=ReplyKeyboardRemove())

    async def cmd_demo_off(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        self.store.disable_demo(update.effective_user.id)
        ctx.user_data.clear()
        await update.message.reply_text("Demo modu kapandı. Dükkân bilgilerini /profil ile güncelleyebilirsin.",
                                        reply_markup=ReplyKeyboardRemove())

    async def cmd_invite(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        link = f"https://t.me/{ctx.bot.username}?start=ref_{update.effective_user.id}"
        await update.message.reply_text(f"Parçacı arkadaşını davet et\n{link}")

    async def cmd_cancel(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        ctx.user_data.clear()
        await update.message.reply_text("Tamam, iptal ettim. Yeni bir parça için fotoğraf atabilirsin.",
                                        reply_markup=ReplyKeyboardRemove())

    async def cmd_surplus(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not (user := await self._require_user(update)):
            return
        if user.is_demo or user.demo_only:
            await update.message.reply_text("Fazla parça kaydetmek için /demo_kapat ve gerekiyorsa /profil kullan.")
            return
        ctx.user_data["mode"] = "surplus"
        await update.message.reply_text(
            "📦 Elindeki fazla/atıl parçanın fotoğrafını at (etiketi görünürse daha iyi).\n"
            "Biri bu parçayı aradığında ilk sana soracağım. Vazgeçmek için /iptal")

    async def cmd_my_surplus(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not (user := await self._require_user(update)):
            return
        items = self.store.surplus_of(user.id)[:25]  # tek mesaja sığsın
        if not items:
            await update.message.reply_text("Kayıtlı fazla parçan yok. Eklemek için /fazla")
            return
        lines = [f"{i}. {e(q.part_name)} · {e(q.vehicle_brand)} {e(q.vehicle_model)}"
                 for i, (_, q) in enumerate(items, 1)]
        buttons = [[(f"🗑️ {i}. kaydı kaldır", f"sx:{sid}")] for i, (sid, _) in enumerate(items, 1)]
        await update.message.reply_text("📦 <b>Fazla parçaların</b>\n" + "\n".join(lines), parse_mode=H,
                                        reply_markup=kb(buttons))

    async def cmd_my_requests(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not (user := await self._require_user(update)):
            return
        reqs = self.store.open_requests_of(user.id)
        if not reqs:
            await update.message.reply_text("Açık talebin yok. Parça aramak için fotoğraf at.")
            return
        for r in reqs:
            offers = self.store.offers_for(r.id)
            await update.message.reply_text(
                f"<b>Talep #{r.id}</b>\n" + "\n".join(e(x) for x in r.query.summary_lines())
                + f"\n📣 {r.recipients} dükkâna soruldu · 💬 {len(offers)} teklif",
                parse_mode=H,
                reply_markup=kb([[("📋 Teklifleri göster", f"ls:{r.id}"), ("❌ Talebi kapat", f"cx:{r.id}")]]))

    async def cmd_profile(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not (user := await self._require_user(update)):
            return
        ok, total = self.store.seller_reputation(user.id)
        text = (f"<b>{e(user.business)}</b>\n📍 {e(user.location)}\n👤 {ROLES[user.role]}\n"
                f"📞 {e(user.phone) if user.phone else 'paylaşılmadı'}")
        if user.is_demo:
            text += "\n🧪 Demo modu açık"
        if user.is_seller:
            text += (f"\n🚗 Markalar: {e(self._list_label(user.brands, ALL_BRANDS))}"
                     f"\n🗂️ Kategoriler: {e(self._list_label(user.categories, ALL_CATEGORIES))}"
                     f"\n⭐ Sorunsuz teslim: {ok}/{total}")
        await update.message.reply_text(text, parse_mode=H, reply_markup=kb([[("✏️ Güncelle", "prof:edit")]]))

    async def cmd_delete(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text(
            "Dükkân bilgilerin, telefonun ve fazla parça kayıtların silinecek; açık taleplerin kapanacak. Emin misin?",
            reply_markup=kb([[("🗑️ Evet, sil", f"del:yes:{self._delete_token(ctx)}"), ("Vazgeç", "del:no")]]))

    @staticmethod
    def _delete_token(ctx: ContextTypes.DEFAULT_TYPE) -> str:
        token = ctx.user_data["del_token"] = secrets.token_hex(3)
        return token

    async def cmd_stats(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_user.id not in self.s.admin_ids:
            return
        st = self.store.stats()
        labels = {
            "kullanici": "Kayıtlı dükkân", "usta": "Usta", "parcaci": "Parçacı", "talep": "Talep",
            "demo_talep": "Demo talep",
            "teklif_alan_talep": "Teklif alan talep", "teklif": "Teklif", "eslesme": "Eşleşme",
            "sorunsuz_teslim": "Sorunsuz teslim", "fazla_parca": "Kayıtlı fazla parça",
            "ilk_teklif_ort_dk": "İlk teklife ort. süre (dk)", "duzeltme": "Yapay zekânın öğrendiği düzeltme",
            "ai_cagri": "Yapay zekâ çağrısı", "ai_harcama_usd": "Yapay zekâ harcaması ($)",
        }
        await update.message.reply_text(
            "📈 <b>VarMı? istatistikleri</b>\n" + "\n".join(f"{labels[k]}: <b>{v if v is not None else '-'}</b>"
                                                           for k, v in st.items()), parse_mode=H)

    async def cmd_users(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_user.id not in self.s.admin_ids:
            return
        users = self.store.list_users()
        if not users:
            await update.message.reply_text("Kayıtlı kullanıcı yok.")
        for group in chunk(users, 10):
            lines = []
            for user in group:
                categories = len(CATEGORIES) if ALL_CATEGORIES in user.categories else len(user.categories)
                active = "askıda" if user.blocked else "evet" if user.active else "hayır"
                demo = "açık" if user.is_demo else "kapalı (demo kaydı)" if user.demo_only else "hayır"
                location = " / ".join(x for x in (user.city, user.district) if x) or "-"
                lines.append(f"<code>{user.id}</code> · {user.role} · {e(user.business)} · {e(location)}\n"
                             f"Kategori: {categories} · Aktif: {active} · Demo: {demo}")
            await update.message.reply_text("<b>Kullanıcılar</b>\n\n" + "\n\n".join(lines), parse_mode=H)

    async def cmd_block(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await self._set_blocked(update, ctx, blocked=True)

    async def cmd_unblock(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await self._set_blocked(update, ctx, blocked=False)

    async def _set_blocked(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, *, blocked: bool) -> None:
        if update.effective_user.id not in self.s.admin_ids:
            return
        if len(ctx.args) != 1 or not re.fullmatch(r"[0-9]{1,19}", ctx.args[0]) or int(ctx.args[0]) >= 2**63:
            await update.message.reply_text(f"Kullanım: /{'engelle' if blocked else 'ac'} <id>")
            return
        uid = int(ctx.args[0])
        user = self.store.get_user(uid)
        try:
            self.store.set_blocked(uid, blocked)
        except StoreError as exc:
            await update.message.reply_text(str(exc))
            return
        await update.message.reply_text(f"{uid} numaralı hesap {'askıya alındı' if blocked else 'açıldı'}.")
        if blocked and user:
            try:
                await ctx.bot.send_message(user.chat_id, SUSPENDED)
            except TelegramError as exc:
                log.info("Askıya alma bildirimi gönderilemedi (%s): %s", uid, exc)

    # ================================================================== kayıt
    async def _onboarding_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, text: str) -> None:
        onb = ctx.user_data["onb"]
        if onb["step"] == "business":
            if len(text) < 2:
                await update.message.reply_text("Dükkânının adını yazar mısın?")
                return
            onb["business"] = text[:80]
            await self._ask_city(update.message, onb)
        elif onb["step"] == "location":
            # Bot güncellenmeden önce başlamış kayıtlar il seçiminden devam eder.
            await self._ask_city(update.message, onb)
        elif onb["step"] == "city_text":
            if not text:
                await update.message.reply_text("Bulunduğun ilin adını yazar mısın?")
                return
            await self._ask_district(update.message, onb, text[:40])
        elif onb["step"] == "district":
            if not text:
                await update.message.reply_text("Hangi sanayi sitesi / ilçe?")
                return
            status, suggestion = check_place(onb.get("city", ""), text)
            onb["district_typed"] = text[:120]
            onb["district_ver"] = onb.get("district_ver", 0) + 1
            if status == "suggest":
                await update.message.reply_text(
                    f"🤔 <b>{e(suggestion)}</b> mı demek istedin?", parse_mode=H,
                    reply_markup=kb([[(f"✅ {suggestion}", f"dist:pick:{suggestion}")],
                                     [(f"Hayır, \"{text[:30]}\" doğru", f"dist:keep:{onb['district_ver']}")]]))
                return
            if status == "unknown":
                sites = SANAYI_SITES.get(onb.get("city", ""), [])
                await update.message.reply_text(
                    f"🤔 {e(onb.get('city', ''))} içinde \"{e(text[:40])}\" adında bir ilçe ya da sanayi sitesi "
                    "bulamadım. Listeden seç, tekrar yaz ya da yazdığın doğruysa devam et.", parse_mode=H,
                    reply_markup=kb([list(r) for r in chunk([(s, f"dist:pick:{s}") for s in sites], 3)]
                                    + [[("Yazdığım doğru, devam", f"dist:keep:{onb['district_ver']}")]]))
                return
            await self._after_district(update.message, onb, suggestion or text[:120])
        elif onb["step"] == "phone" and text == SKIP_PHONE:
            await self._finish_onboarding(update, ctx, phone=None)
        else:
            await update.message.reply_text("Yukarıdaki düğmelerden seçim yapar mısın? Baştan başlamak için /start")

    async def _ask_city(self, message: Message, onb: dict) -> None:
        onb["step"] = "city"
        cities = [(city, f"city:{i}") for i, city in enumerate(CITIES)]
        await message.reply_text("📍 Hangi ildesin?", reply_markup=kb(chunk(cities, 3) + [[("Diğer il", "city:other")]]))

    async def _ask_district(self, message: Message, onb: dict, city: str) -> None:
        onb.update(city=city, step="district")
        sites = SANAYI_SITES.get(city, [])
        markup = kb([list(r) for r in chunk([(s, f"dist:pick:{s}") for s in sites], 3)]) if sites else None
        await message.reply_text("📍 Hangi sanayi sitesi / ilçe?" + (" Listeden seç ya da yaz." if sites else ""),
                                 reply_markup=markup)

    async def _after_district(self, message: Message, onb: dict, district: str) -> None:
        onb["district"] = district
        onb.pop("district_typed", None)
        if onb["role"] in ("parcaci", "ikisi"):
            onb.update(step="brands", brands=[])
            await message.reply_text("🚗 Hangi markaların parçalarıyla ilgileniyorsun? (birden çok seçebilirsin)",
                                     reply_markup=self._multi_kb("br", BRANDS, []))
        else:
            await self._ask_phone(message, onb)

    async def _cb_district(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        onb = ctx.user_data.get("onb")
        if not onb or onb.get("step") != "district":
            await cq.answer("Bu seçim artık geçerli değil.")
            return
        action, _, value = rest.partition(":")
        if action == "pick" and value in known_places(onb.get("city", "")):
            district = value
        elif action == "keep" and onb.get("district_typed") and value == str(onb.get("district_ver")):
            district = onb["district_typed"]
        else:
            await cq.answer("Bu seçim artık geçerli değil.")
            return
        await cq.answer()
        await show_choice(cq, f"📍 {district}, {onb.get('city', '')} ✔️")
        await self._after_district(cq.message, onb, district)

    async def _cb_city(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        onb = ctx.user_data.get("onb")
        if not onb or onb.get("step") != "city":
            await cq.answer("Bu seçim artık geçerli değil.")
            return
        cities = {str(i): city for i, city in enumerate(CITIES)}
        if rest != "other" and rest not in cities:
            await cq.answer("Geçerli bir il seç.")
            return
        await cq.answer()
        await show_choice(cq, f"📍 İl: {cities.get(rest, 'Diğer il')} ✔️")
        if rest == "other":
            onb["step"] = "city_text"
            await cq.message.reply_text("📍 Bulunduğun ilin adını yaz.")
        else:
            await self._ask_district(cq.message, onb, cities[rest])

    def _multi_kb(self, prefix: str, options: list[str], selected: list[str]) -> InlineKeyboardMarkup:
        all_on = (ALL_BRANDS if prefix == "br" else ALL_CATEGORIES) in selected
        buttons = [(("✅ " if all_on or o in selected else "") + o, f"{prefix}:{i}") for i, o in enumerate(options)]
        rows = [[("⚡ Hepsi, devam", f"{prefix}:allok")]] + [list(r) for r in chunk(buttons, 2 if prefix == "ct" else 3)]
        rows.append([(("✅ " if all_on else "") + "Hepsi", f"{prefix}:all"), ("➡️ Tamam", f"{prefix}:ok")])
        return kb(rows)

    async def _ask_phone(self, message: Message, onb: dict) -> None:
        onb["step"] = "phone"
        await message.reply_text(
            "📞 Teklif seçildiğinde karşı tarafın seni arayabilmesi için numaranı paylaşır mısın?\n"
            "(Numaran sadece eşleştiğin kişiye gösterilir.)",
            reply_markup=ReplyKeyboardMarkup([[KeyboardButton("📱 Numaramı paylaş", request_contact=True)],
                                              [KeyboardButton(SKIP_PHONE)]], resize_keyboard=True,
                                             one_time_keyboard=True))

    async def on_contact(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._is_suspended(update):
            return
        contact = update.message.contact
        if contact.user_id != update.effective_user.id:
            await update.message.reply_text("Lütfen kendi numaranı paylaş düğmesini kullan.")
            return
        onb = ctx.user_data.get("onb")
        if onb and onb.get("step") == "phone":
            await self._finish_onboarding(update, ctx, phone=contact.phone_number)
        elif self.store.get_user(update.effective_user.id):
            self.store.set_phone(update.effective_user.id, contact.phone_number)
            await update.message.reply_text("📞 Numaran güncellendi.", reply_markup=ReplyKeyboardRemove())

    async def _finish_onboarding(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, phone: str | None) -> None:
        onb = ctx.user_data.pop("onb")
        if "city" not in onb:
            ctx.user_data["onb"] = onb
            await self._ask_city(update.message, onb)
            return
        tg_user = update.effective_user
        user = self.store.upsert_user(
            user_id=tg_user.id, chat_id=update.effective_chat.id, role=onb["role"], business=onb["business"],
            city=onb["city"], district=onb["district"], brands=onb.get("brands", []), categories=onb.get("categories", []),
            phone=phone, username=tg_user.username)
        backlog = self.store.open_requests_for_seller(user, max_recipients=self.s.max_recipients)
        if user.role == "usta":
            next_step = "Artık parça aramak için fotoğraf atman yeterli 📸"
        else:
            next_step = ("Sana uygun talepler geldiğinde haber vereceğim 🔔\n"
                         "Elindeki atıl parçaları /fazla ile eklersen, arayan olduğunda ilk sana sorulur.")
        await update.message.reply_text(f"✅ Kaydın tamam, <b>{e(user.business)}</b>!\n{next_step}",
                                        parse_mode=H, reply_markup=ReplyKeyboardRemove())
        for req in backlog:  # katılmadan önce açılmış, ona uyan açık talepler
            if await self._send_request_card(ctx, req, user):
                self.store.record_delivery(req.id, user.id)

    # ============================================================ mesajlar
    async def _is_suspended(self, update: Update) -> bool:
        if self.store.is_suspended(update.effective_user.id):
            await update.effective_message.reply_text(SUSPENDED)
            return True
        return False

    async def _require_user(self, update: Update) -> User | None:
        user = self.store.get_user(update.effective_user.id)
        if not user and not await self._is_suspended(update):
            await update.effective_message.reply_text("Önce kısa bir kayıt yapalım: /start")
        return user

    async def on_photo(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if "onb" in ctx.user_data:
            if not await self._is_suspended(update):
                await update.message.reply_text("Önce kaydını tamamlayalım 🙂")
            return
        if not await self._require_user(update):
            return
        msg = update.message
        if msg.photo:
            file_id, media_type = msg.photo[-1].file_id, "image/jpeg"
        else:
            file_id, media_type = msg.document.file_id, msg.document.mime_type or "image/jpeg"
            if media_type not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
                await msg.reply_text("Bu dosya türünü okuyamıyorum; fotoğraf olarak gönderir misin?")
                return
        pending = ctx.user_data.get("pending")
        if ctx.user_data.get("mode") == "await_extra_photo" and pending:
            await self._reidentify(update.message, ctx, pending, extra=(file_id, media_type))
            return
        purpose = "surplus" if ctx.user_data.get("mode") == "surplus" else "request"
        await self._identify(update.message, ctx, purpose=purpose, file_id=file_id, media_type=media_type,
                             text=msg.caption)

    async def on_voice(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Sesli mesaj → yazı → normal yazılı talep akışı."""
        if "onb" in ctx.user_data:
            if not await self._is_suspended(update):
                await update.message.reply_text("Önce kaydını tamamlayalım 🙂")
            return
        if not await self._require_user(update):
            return
        msg = update.message
        voice = msg.voice or msg.audio
        if not hasattr(self.ai, "transcribe") or voice is None:
            await msg.reply_text("🎙️ Sesli mesajı şu an anlayamıyorum; parçanın fotoğrafını at ya da yaz.")
            return
        seconds = int(getattr(voice, "duration", 0) or 0)
        if seconds > 60:
            await msg.reply_text("🎙️ Sesli mesaj en fazla 1 dakika olsun; kısaca parçayı ve aracı söyle.")
            return
        status = await msg.reply_text("🎙️ Dinliyorum…")
        try:
            file = await ctx.bot.get_file(voice.file_id)
            audio = bytes(await file.download_as_bytearray())
            text = await self.ai.transcribe(audio, seconds=seconds)
        except AIError as exc:
            await status.edit_text(f"😕 {exc} Yazarak da gönderebilirsin.")
            return
        except TelegramError:
            await status.edit_text("😕 Sesli mesajı indiremedim, tekrar dener misin?")
            return
        if len(text) < 3:
            await status.edit_text("🎙️ Anlaşılmadı; biraz daha yavaş tekrar söyler misin ya da yazar mısın?")
            return
        await status.edit_text(f"🎙️ Anladığım: <i>“{e(text[:300])}”</i>", parse_mode=H)
        await self._handle_text(update, ctx, text[:500])

    async def on_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await self._handle_text(update, ctx, update.message.text.strip())

    async def _handle_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, text: str) -> None:
        if "onb" in ctx.user_data:
            if not await self._is_suspended(update):
                await self._onboarding_text(update, ctx, text)
            return
        if not await self._require_user(update):
            return
        mode = ctx.user_data.get("mode")
        if mode == "await_correction" and (pending := ctx.user_data.get("pending")):
            await self._reidentify(update.message, ctx, pending, correction=text[:300])
        elif mode == "await_price":
            await self._on_price(update, ctx, text)
        elif mode == "await_budget" and (pending := ctx.user_data.get("pending")):
            price = parse_price(text)
            if price is None:
                await update.message.reply_text("Fiyat tavanını TL olarak, kuruşsuz yaz. Örn. 4.200")
                return
            pending.update(max_price=price, show_options=False)
            ctx.user_data["mode"] = None
            await self._show_query_card(update.message.reply_text, pending)
        elif mode == "await_takas_note":
            await self._submit_offer(update.message, ctx, kind="takas", note=text[:200],
                                     seller_id=update.effective_user.id)
        elif len(text) < 4:
            await update.message.reply_text("Aradığın parçanın fotoğrafını at ya da biraz daha detaylı yaz 🙂\n/yardim")
        else:
            purpose = "surplus" if mode == "surplus" else "request"
            await self._identify(update.message, ctx, purpose=purpose, file_id=None, media_type="", text=text)

    async def _download(self, ctx: ContextTypes.DEFAULT_TYPE, file_id: str) -> bytes:
        tg_file = await ctx.bot.get_file(file_id)
        return bytes(await tg_file.download_as_bytearray())

    async def _reidentify(self, message: Message, ctx: ContextTypes.DEFAULT_TYPE, pending: dict, *,
                          correction: str | None = None, extra: tuple[str, str] | None = None) -> None:
        corrections = list(pending.get("corrections", [])) + ([correction] if correction else [])
        extras = list(pending.get("extra", [])) + ([list(extra)] if extra else [])
        await self._identify(message, ctx, purpose=pending["purpose"], file_id=pending.get("file_id"),
                             media_type=pending.get("media_type", "image/jpeg"), text=pending.get("text"),
                             corrections=corrections, extra=extras, first_query=pending.get("first_query"),
                             scope=pending.get("scope", "city"), max_price=pending.get("max_price"))

    async def _identify(self, message: Message, ctx: ContextTypes.DEFAULT_TYPE, *, purpose: str,
                        file_id: str | None, media_type: str, text: str | None,
                        corrections: list[str] | None = None, extra: list[list[str]] | None = None,
                        first_query: dict | None = None, scope: str = "city", max_price: int | None = None) -> None:
        uid = message.chat_id
        user = self.store.get_user(uid)
        if not user or (user.demo_only and not user.is_demo):
            await message.reply_text("Gerçek bir talep açmak için /profil ile kaydını tamamla ya da /demo yaz.")
            return
        if self.s.user_hourly_ai_limit and self.store.ai_requests_since(uid, 3600) >= self.s.user_hourly_ai_limit:
            await message.reply_text("⏳ Son bir saatte çok fazla parça sorguladın; biraz sonra tekrar dener misin?")
            return
        self.store.note_ai_request(uid)
        ver = ctx.user_data["ver"] = ctx.user_data.get("ver", 0) + 1  # bu sorgunun sürümü
        status = await message.reply_text("🔍 Parçayı tanıyorum…")
        corrections, extra = corrections or [], extra or []
        if not file_id and extra:  # yazıyla başlayıp sonra fotoğraf eklendiyse ilk fotoğraf ana fotoğraf olur
            file_id, media_type = extra[0]
            extra = extra[1:]
        try:
            image = await self._download(ctx, file_id) if file_id else None
            extra_images = [(await self._download(ctx, fid), mt) for fid, mt in extra]
            with self.store.ai_usage_scope(is_demo=user.is_demo):
                query = await self.ai.identify(image=image, media_type=media_type, text=text,
                                               correction="; ".join(corrections) or None,
                                               extra_images=extra_images or None,
                                               examples=self.store.learning_examples())
        except AIError as exc:
            await status.edit_text(f"😕 {exc} Tekrar dener misin?")
            return
        except TelegramError:
            await status.edit_text("😕 Fotoğrafı indiremedim (çok büyük olabilir). Fotoğraf olarak tekrar gönderir misin?")
            return
        if ctx.user_data.get("ver") != ver or user.is_demo != getattr(self.store.get_user(uid), "is_demo", None):
            # bu arada yeni bir fotoğraf/yazı geldi, /iptal ya da demo değişti: eski sonucu gösterme
            await status.edit_text("↩️ Bu sorgu yerine daha yenisine bakıyorum.")
            return
        if query.photo_kind == "arac_degil":
            ctx.user_data.pop("pending", None)
            ctx.user_data["mode"] = "surplus" if purpose == "surplus" else None
            await status.edit_text("Bu bir araç parçası gibi görünmüyor. Parçanın fotoğrafını atabilir ya da adını yazabilirsin.")
            return
        candidates = query.candidates
        if query.photo_kind == "arac_tamami" and (not query.part_name.strip() or not (text or corrections)):
            candidates = COMMON_VEHICLE_PARTS
        elif not candidates and not query.part_name.strip() and query.vehicle_brand not in ("", "Bilinmiyor"):
            candidates = COMMON_VEHICLE_PARTS  # yalnızca araç yazıldı ("passat"): sık parçaları öner
        draft = secrets.token_hex(3)
        pending = {"id": draft, "purpose": purpose, "file_id": file_id, "media_type": media_type,
                   "text": text, "query": query.model_dump(), "corrections": corrections, "extra": extra,
                   "first_query": first_query or query.model_dump(), "scope": scope, "max_price": max_price,
                   "is_demo": user.is_demo, "choices": [c.model_dump() for c in candidates if c.part_name.strip()]}
        ctx.user_data["pending"] = pending
        ctx.user_data["mode"] = None if purpose == "request" else "surplus"
        await self._show_query_card(status.edit_text, pending)

    async def _show_query_card(self, send, pending: dict) -> None:
        draft = pending["id"]
        query = PartQuery.model_validate(pending["query"])
        buttons = [[("✏️ Düzelt", f"q:fix:{draft}"), ("📷 Fotoğraf ekle", f"q:add:{draft}")],
                   [("❌ Vazgeç", f"q:no:{draft}")]]
        choices = pending.get("choices", [])
        if choices or not query.part_name.strip():
            head = PHOTO_CHOICE_HEADS.get(query.photo_kind, "Hangi parçayı arıyorsun?")
            lines = [f"<b>{head}</b>"]
            if vehicle := query.vehicle_label():
                lines.append(f"🚗 Araç: {e(vehicle)}")
            if query.warning_explanation:
                lines.append(e(query.warning_explanation))
            if not choices:
                lines.append(e(query.missing_info_question or "Parçayı belirtir misin?"))
            options = [[(choice["part_name"], f"q:pick:{draft}:{i}")] for i, choice in enumerate(choices)]
            await send("\n".join(lines), parse_mode=H, reply_markup=kb(options + buttons))
            return
        lines = query.summary_lines()
        if query.missing_info_question:
            lines.append(f"\n❓ {query.missing_info_question}")
        if query.confidence != "yüksek" and not query.oem_codes:
            lines.append("💡 Parçanın etiketinin ya da numarasının fotoğrafını eklersen çok daha kesin bulurum.")
        if pending["purpose"] != "request":
            await send("<b>Fazla parça olarak kaydedeyim mi?</b>\n" + "\n".join(e(x) for x in lines), parse_mode=H,
                       reply_markup=kb([[("✅ Doğru, kaydet", f"q:ok:{draft}")], *buttons]))
            return
        scope = pending.get("scope", "city")
        if pending.get("is_demo"):
            lines.append("🧪 Demo · 3 örnek dükkân")
        else:
            lines.append(REQUEST_SCOPES[scope])
        if pending.get("max_price"):
            lines.append(f"💰 En fazla {tl(pending['max_price'])}")
        text = "<b>Bunu mu arıyorsun?</b>\n" + "\n".join(e(x) for x in lines)
        if pending.get("show_options"):  # ⚙️ Seçenekler açıkken: kapsam ve fiyat tavanı
            budget = f"💰 Fiyat tavanı · {tl(pending['max_price'])}" if pending.get("max_price") else "💰 Fiyat tavanı"
            rows = [] if pending.get("is_demo") else [
                [("✅ " + label if key == scope else label, f"q:{key}:{draft}")] for key, label in REQUEST_SCOPES.items()]
            rows += [[(budget, f"q:budget:{draft}")], [("⬅️ Geri", f"q:back:{draft}")]]
            await send(text, parse_mode=H, reply_markup=kb(rows))
            return
        await send(text, parse_mode=H, reply_markup=kb([
            [("✅ Doğru, dükkânlara sor", f"q:ok:{draft}")],
            [("✏️ Düzelt", f"q:fix:{draft}"), ("📷 Fotoğraf ekle", f"q:add:{draft}")],
            [("⚙️ Seçenekler", f"q:opt:{draft}"), ("❌ Vazgeç", f"q:no:{draft}")]]))

    # ============================================================= callbacks
    async def on_callback(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        cq = update.callback_query
        data = cq.data or ""
        prefix, _, rest = data.partition(":")
        if prefix != "del" and self.store.is_suspended(update.effective_user.id):
            await cq.answer(SUSPENDED, show_alert=True)
            return
        handler = {
            "role": self._cb_role, "city": self._cb_city, "dist": self._cb_district, "br": self._cb_multi, "ct": self._cb_multi,
            "prof": self._cb_profile,
            "q": self._cb_query, "r": self._cb_response, "cd": self._cb_condition, "sel": self._cb_select,
            "ls": self._cb_list_offers, "cx": self._cb_cancel_request, "sx": self._cb_remove_surplus,
            "fu": self._cb_followup, "del": self._cb_delete,
        }.get(prefix)
        if not handler:
            await cq.answer()
            return
        try:
            await handler(update, ctx, rest)
        except StoreError as exc:
            await cq.answer(str(exc), show_alert=True)

    async def _cb_role(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, role: str) -> None:
        cq = update.callback_query
        if role not in ROLES:
            await cq.answer()
            return
        ctx.user_data.clear()
        ctx.user_data["onb"] = {"step": "business", "role": role}
        await cq.answer()
        await cq.edit_message_reply_markup(None)
        await cq.message.reply_text(f"{ROLES[role]} ✔️\n\n🏪 Dükkânının adı ne?")

    async def _cb_profile(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        await update.callback_query.answer()
        await self._start_onboarding(update.callback_query.message)

    async def _cb_multi(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        prefix = cq.data.split(":")[0]
        onb = ctx.user_data.get("onb")
        field, options, all_key = (("brands", BRANDS, ALL_BRANDS) if prefix == "br"
                                   else ("categories", CATEGORIES, ALL_CATEGORIES))
        if not onb or onb.get("step") != field:
            await cq.answer("Bu seçim artık geçerli değil.")
            return
        if rest == "allok":  # tek dokunuşla hepsi
            onb[field] = [all_key]
            rest = "ok"
        selected: list[str] = onb.setdefault(field, [])
        if rest == "ok":
            if not selected:
                await cq.answer("En az bir seçim yap.", show_alert=True)
                return
            await cq.answer()
            label = "Markalar" if field == "brands" else "Kategoriler"
            await show_choice(cq, f"✔️ {label}: {self._list_label(selected, all_key)}")
            if field == "brands":
                onb.update(step="categories", categories=[])
                await cq.message.reply_text("🗂️ Hangi parça kategorilerinde iş yapıyorsun? "
                                            "Bu kategorilerdeki talepler sana gelecek.",
                                            reply_markup=self._multi_kb("ct", CATEGORIES, []))
            else:
                await self._ask_phone(cq.message, onb)
            return
        if rest == "all":
            onb[field] = [] if all_key in selected else [all_key]
        else:
            option = options[int(rest)]
            if all_key in selected:
                selected.clear()
            selected.remove(option) if option in selected else selected.append(option)
        await cq.answer()
        await cq.edit_message_reply_markup(self._multi_kb(prefix, options, onb[field]))

    async def _cb_query(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        action, _, payload = rest.partition(":")
        draft, separator, index = payload.partition(":")
        pending = ctx.user_data.get("pending")
        if not pending or draft != pending.get("id"):
            await cq.answer("Bu kart eski; en son gelen karttan devam et ya da yeni fotoğraf at.", show_alert=True)
            return
        choices = pending.get("choices", [])
        query = PartQuery.model_validate(pending["query"])
        actions = {"no", "add", "fix"}
        if choices:
            actions.add("pick")
        elif query.part_name.strip():
            actions.add("ok")
            if pending["purpose"] == "request":
                actions.update(REQUEST_SCOPES)
                actions.update({"budget", "opt", "back"})
        if action not in actions or separator != (":" if action == "pick" else ""):
            await cq.answer("Bu seçim artık geçerli değil.", show_alert=True)
            return
        if action == "ok":  # aynı kartın iki kez onaylanmasını engelle (await'ten önce sahiplen)
            ctx.user_data.pop("pending", None)
        if action == "pick":
            if index not in {str(i) for i in range(len(choices))}:
                await cq.answer("Bu seçim artık geçerli değil.", show_alert=True)
                return
            choice = choices[int(index)]
            query = query.model_copy(update={**choice, "candidates": [], "oem_codes": [],
                                            "missing_info_question": ""})
            pending.update(id=secrets.token_hex(3), query=query.model_dump(), choices=[])
            await cq.answer()
            await self._show_query_card(cq.message.edit_text, pending)
            return
        await cq.answer()
        if action in ("opt", "back"):
            pending["show_options"] = action == "opt"
            await self._show_query_card(cq.message.edit_text, pending)
            return
        if action in REQUEST_SCOPES:
            if pending.get("scope", "city") != action:
                pending["scope"] = action
                await self._show_query_card(cq.message.edit_text, pending)
            return
        if action == "budget":
            ctx.user_data["mode"] = "await_budget"
            await clear_buttons(cq)
            await cq.message.reply_text("💰 En fazla kaç TL ödemek istersin? Örn. 4.200")
            return
        if action == "no":
            ctx.user_data.pop("pending", None)
            ctx.user_data["mode"] = None
            await cq.edit_message_reply_markup(None)
            await cq.message.reply_text("Tamam, vazgeçtim.")
            return
        if action == "add":
            ctx.user_data["mode"] = "await_extra_photo"
            await cq.edit_message_reply_markup(None)
            await cq.message.reply_text("📷 Etiketin, parça numarasının ya da parçanın başka açıdan fotoğrafını at.")
            return
        if action == "fix":
            ctx.user_data["mode"] = "await_correction"
            await cq.edit_message_reply_markup(None)
            await cq.message.reply_text("✏️ Neyi düzelteyim? Örn: <i>\"Passat değil Golf 7, 2016, 1.6 TDI\"</i>",
                                        parse_mode=H)
            return
        # onay
        ctx.user_data.pop("pending", None)
        ctx.user_data["mode"] = None
        await cq.edit_message_reply_markup(None)
        user = self.store.get_user(update.effective_user.id)
        if not user:
            return
        if bool(pending.get("is_demo")) != user.is_demo:
            await cq.message.reply_text("Bu kart demo moduna geçmeden önceydi; parçayı tekrar gönderir misin?")
            return
        if pending.get("corrections"):  # usta düzeltti: bir sonraki tanımada örnek olarak kullanılır
            self.store.add_correction(user_id=user.id, raw_text=pending.get("text"),
                                      had_photo=bool(pending.get("file_id")),
                                      correction="; ".join(pending["corrections"]),
                                      first=PartQuery.model_validate(pending["first_query"]), final=query,
                                      is_demo=user.is_demo)
        if pending["purpose"] == "surplus":
            self.store.add_surplus(user.id, query, pending.get("file_id"))
            await cq.message.reply_text("📦 Kaydettim! Biri bu parçayı aradığında ilk sana soracağım.\n"
                                        "Başka parça eklemek için /fazla · Listen: /fazlalarim")
            return
        req = self.store.create_request(user.id, query, photo_file_id=pending.get("file_id"),
                                        raw_text=pending.get("text"), window_minutes=self.s.offer_window_minutes,
                                        scope=pending.get("scope", "city"), max_price=pending.get("max_price"))
        if req.is_demo:
            await cq.message.reply_text(
                f"🧪 Talep <b>#{req.id}</b> 3 demo dükkâna iletildi. Örnek teklifler 5–20 saniye içinde burada.",
                parse_mode=H)
            return
        await self._fan_out(ctx, req, cq.message)

    async def _fan_out(self, ctx: ContextTypes.DEFAULT_TYPE, req: Request, reply_to: Message) -> None:
        sending = await reply_to.reply_text("📣 Dükkânlara soruyorum…")
        # Kategori içindeki kayıtlı fazla parçalarla yapay zekâ eşleştirmesi
        ai_hits: dict[int, str] = {}
        candidates = self.store.surplus_candidates(req)
        if candidates:
            try:
                matched = await self.ai.match_candidates(req.query, {sid: q for sid, (_, q) in candidates.items()})
                ai_hits = {candidates[sid][0]: reason for sid, reason in matched.items()}
            except AIError:
                log.warning("Fazla parça eşleştirmesi atlandı (talep %s)", req.id)
        recipients = self.store.pick_recipients(req, self.s.max_recipients, priority_owner_ids=list(ai_hits))
        exact = self.store.exact_surplus_owner_ids(req)
        sent = 0
        for rec in recipients:
            current = self.store.get_request(req.id)
            if not current or current.status != "open":  # bu arada kapatıldıysa gönderimi durdur
                break
            reason = ai_hits.get(rec.id) or ("Parça bilgileri aynı." if rec.id in exact else None)
            if await self._send_request_card(ctx, req, rec, reason):
                self.store.record_delivery(req.id, rec.id)
                sent += 1
        if sent == 0:
            await sending.edit_text(
                "😕 Şu an bu kategori ve markaya bakan kayıtlı dükkân yok. Talebini açık tutuyorum; "
                "yeni dükkânlar katıldıkça ileteceğim. Çevrendeki parçacıları da davet edebilirsin 🙏")
            return
        await sending.edit_text(
            f"📣 Talep <b>#{req.id}</b> {sent} dükkâna gitti. Teklifler geldikçe buraya düşecek; "
            f"{self.s.offer_window_minutes} dk sonra karşılaştırmalı özet göndereceğim.", parse_mode=H)

    async def _send_request_card(self, ctx: ContextTypes.DEFAULT_TYPE, req: Request, rec: User,
                                 surplus_reason: str | None = None) -> bool:
        """Talep kartını bir parçacıya gönderir; başarılıysa True."""
        card = "\n".join(e(x) for x in req.query.summary_lines())
        buyer = self.store.get_user(req.requester_id)
        if buyer and buyer.location:
            card += f"\n📍 Ustanın konumu: {e(buyer.location)}"
        if req.max_price is not None:
            card += f"\n💰 Bütçe: en fazla {tl(req.max_price)}"
        if req.raw_text:
            card += f"\n📝 \"{e(req.raw_text[:200])}\""
        if surplus_reason:
            card += f"\n\n📦 <b>Kayıtlı fazla parçanla eşleşti:</b> {e(surplus_reason[:150])}"
        text = f"🔎 <b>Parça aranıyor · #{req.id}</b>\n{card}\n\nSende var mı?"
        buttons = kb([[("✅ Var", f"r:{req.id}:var"), ("❌ Yok", f"r:{req.id}:yok"),
                       ("🔁 Takas", f"r:{req.id}:takas")]])
        try:
            if req.photo_file_id:
                if len(text) <= 1000:  # Telegram fotoğraf açıklaması sınırı 1024
                    await ctx.bot.send_photo(rec.chat_id, req.photo_file_id, caption=text, parse_mode=H,
                                             reply_markup=buttons)
                else:
                    try:
                        await ctx.bot.send_photo(rec.chat_id, req.photo_file_id)
                    except BadRequest:  # dosya olarak gönderilmiş görsel
                        await ctx.bot.send_document(rec.chat_id, req.photo_file_id)
                    await ctx.bot.send_message(rec.chat_id, text, parse_mode=H, reply_markup=buttons)
            else:
                await ctx.bot.send_message(rec.chat_id, text, parse_mode=H, reply_markup=buttons)
            return True
        except TelegramError as exc:
            log.info("Talep %s, %s kullanıcısına gönderilemedi: %s", req.id, rec.id, exc)
            return False

    async def _cb_response(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        req_id_s, _, answer = rest.partition(":")
        req = self.store.record_response(int(req_id_s), update.effective_user.id, answer)
        await cq.answer()
        await cq.edit_message_reply_markup(None)
        if answer == "yok":
            await cq.message.reply_text(f"👍 Talep #{req.id}: \"yok\" olarak not ettim, teşekkürler.")
            return
        previous = (ctx.user_data.get("offer_ctx") or {}).get("request_id")
        if previous and previous != req.id and ctx.user_data.get("mode") in ("await_price", "await_takas_note"):
            await cq.message.reply_text(f"ℹ️ Talep #{previous} için yarım kalan teklifin iptal edildi; "
                                        f"şimdi Talep #{req.id} için devam ediyoruz.")
        ctx.user_data["offer_ctx"] = {"request_id": req.id}
        if answer == "var":
            ctx.user_data["mode"] = "await_price"
            await cq.message.reply_text(f"💰 Talep #{req.id} · <b>{e(req.query.part_name)}</b> için fiyatın kaç TL? "
                                        "(sadece rakam, örn. 4200)", parse_mode=H)
        else:
            ctx.user_data["mode"] = "await_takas_note"
            await cq.message.reply_text(f"🔁 Talep #{req.id} için karşılığında ne istersin? Kısaca yaz.")

    async def _on_price(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, text: str) -> None:
        price = parse_price(text)
        if price is None:
            await update.message.reply_text("Fiyatı TL olarak, kuruşsuz yazar mısın? (örn. 4200 ya da 4.200)")
            return
        rid = (ctx.user_data.get("offer_ctx") or {}).get("request_id")
        try:
            self.store.check_offer_price(rid, price)
        except StoreError as exc:
            if "bütçesi" not in str(exc):  # talep kapandı/bulunamadı: fiyat bekleme modundan çık
                ctx.user_data.pop("offer_ctx", None)
                ctx.user_data["mode"] = None
            await update.message.reply_text(f"😕 {exc}")
            return
        await update.message.reply_text(
            f"Talep #{rid} · Parça durumu? ({tl(price)})",
            reply_markup=kb([[(label, f"cd:{rid}:{key}:{price}") for key, label in CONDITIONS.items()]]))

    async def _cb_condition(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        parts = rest.split(":")
        if len(parts) != 3 or parts[1] not in CONDITIONS or not parts[0].isdigit() or not parts[2].isdigit():
            await cq.answer("Bu kart artık geçerli değil.", show_alert=True)
            return
        rid, cond, price = int(parts[0]), parts[1], int(parts[2])
        self.store.check_offer_price(rid, price)
        await cq.answer()
        await clear_buttons(cq)
        await self._submit_offer(cq.message, ctx, kind="satis", price=price, condition=cond,
                                 seller_id=update.effective_user.id, request_id=rid)

    async def _submit_offer(self, message: Message, ctx: ContextTypes.DEFAULT_TYPE, *, kind: str,
                            price: int | None = None, condition: str | None = None, note: str | None = None,
                            seller_id: int, request_id: int | None = None) -> None:
        offer_ctx = ctx.user_data.get("offer_ctx") or {}
        if request_id is None:
            request_id = offer_ctx.get("request_id", -1)
        if offer_ctx.get("request_id") == request_id:
            ctx.user_data.pop("offer_ctx", None)
            ctx.user_data["mode"] = None
        try:
            offer = self.store.add_offer(request_id=request_id, seller_id=seller_id,
                                         kind=kind, price=price, condition=condition, note=note)
        except StoreError as exc:
            await message.reply_text(f"😕 {exc}")
            return
        await message.reply_text(f"✅ Talep #{request_id} için teklifin ustaya iletildi. Seçilirse iletişim "
                                 "bilgileriniz karşılıklı paylaşılacak.")
        req = self.store.get_request(offer.request_id)
        await self._notify_offer(ctx, req, offer)

    async def _notify_offer(self, ctx: ContextTypes.DEFAULT_TYPE, req: Request, offer: Offer) -> None:
        buyer = self.store.get_user(req.requester_id)
        if buyer:
            try:
                await ctx.bot.send_message(buyer.chat_id, self._offer_card(offer, req, new=True), parse_mode=H,
                                           reply_markup=kb([[("✅ Bunu seç", f"sel:{offer.id}")]]))
            except TelegramError as exc:
                log.info("Teklif %s ustaya iletilemedi: %s", offer.id, exc)

    def _offer_card(self, offer: Offer, req: Request, *, new: bool = False, rank: str = "") -> str:
        seller = self.store.get_user(offer.seller_id)
        name = f"{e(seller.business)} · {e(seller.location)}" if seller else "(silinmiş dükkân)"
        ok, total = self.store.seller_reputation(offer.seller_id)
        head = f"💬 <b>Talep #{req.id} için yeni teklif</b>\n" if new else f"<b>{rank}</b> "
        lines = [f"{head}🏪 {name}"]
        if req.is_demo:
            lines.append("🧪 demo")
        if offer.kind == "satis":
            lines.append(f"💰 <b>{tl(offer.price)}</b> · {CONDITIONS.get(offer.condition, '')}")
        else:
            lines.append(f"🔁 Takas teklifi · istediği: {e(offer.note or '-')}")
        if offer.response_seconds is not None:
            if req.is_demo:
                lines.append(f"⏱️ {offer.response_seconds} saniyede cevap verdi")
            else:
                lines.append(f"⏱️ {max(1, round(offer.response_seconds / 60))} dk'da cevap verdi")
        if total:
            lines.append(f"⭐ {ok}/{total} sorunsuz teslim")
        if offer.kind == "satis":
            peers = [o.price for o in self.store.offers_for(req.id)
                     if o.kind == "satis" and o.id != offer.id and o.price
                     and (not new or o.id < offer.id)]  # yeni teklif yalnızca öncekilerle kıyaslanır
            history = self.store.price_history(req.part_key, exclude_request=req.id)
            lines.append(insight(offer.price, peers=peers, history=history, ref=self.refs.get(req.part_key)))
        return "\n".join(lines)

    async def _cb_list_offers(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        req = self.store.get_request(int(rest))
        if not req or req.requester_id != update.effective_user.id:
            raise StoreError("Talep bulunamadı.")
        self.store.require_open(req)
        await cq.answer()
        await self._send_summary(ctx, req, final=False)

    async def _send_summary(self, ctx: ContextTypes.DEFAULT_TYPE, req: Request, *, final: bool) -> None:
        buyer = self.store.get_user(req.requester_id)
        if not buyer:
            return
        offers = [o for o in self.store.offers_for(req.id) if o.status == "active" and self.store.get_user(o.seller_id)]
        if not offers:
            text = (f"⏳ Talep <b>#{req.id}</b> ({e(req.query.part_name)}): {req.recipients} dükkâna soruldu, "
                    "henüz teklif gelmedi. Gelirse hemen ileteceğim. Kapatmak için /taleplerim")
            await ctx.bot.send_message(buyer.chat_id, text, parse_mode=H)
            return
        sales = [o for o in offers if o.kind == "satis"]
        history = self.store.price_history(req.part_key, exclude_request=req.id)
        above_market = set()
        for offer in sales:
            pool = history + [peer.price for peer in sales if peer.id != offer.id]
            if pool and offer.price * 10 > median(pool) * 13:
                above_market.add(offer.id)
        cheapest = min(sales, key=lambda o: o.price, default=None)
        sales.sort(key=lambda o: (o.id in above_market, o.price))
        swaps = [o for o in offers if o.kind == "takas"]
        ordered = sales + swaps
        head = f"📋 <b>Talep #{req.id} · {e(req.query.part_name)}</b> — {len(ordered)} teklif"
        if final:
            head += f" ({req.recipients} dükkâna soruldu)"
        blocks = [head]
        for i, o in enumerate(ordered, 1):
            tag = " 🏆 en uygun" if o is cheapest and len(sales) > 1 else ""
            if o.id in above_market:
                tag += " ⚠️ piyasanın üstünde"
            blocks.append(self._offer_card(o, req, rank=f"{i}.{tag}"))
        buttons = [[(f"✅ {i}. teklifi seç", f"sel:{o.id}")] for i, o in enumerate(ordered, 1)]
        chunks, current = [], ""
        for block in blocks:  # Telegram mesaj sınırı 4096 karakter
            if current and len(current) + len(block) + 2 > 3800:
                chunks.append(current)
                current = block
            else:
                current = f"{current}\n\n{block}" if current else block
        chunks.append(current)
        for i, chunk in enumerate(chunks):
            last = i == len(chunks) - 1
            await ctx.bot.send_message(buyer.chat_id, chunk, parse_mode=H, reply_markup=kb(buttons) if last else None)

    async def _cb_select(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        match = self.store.select_offer(int(rest), update.effective_user.id, self.s.followup_hours)
        await cq.answer("Seçildi ✅")
        await clear_buttons(cq)
        req = self.store.get_request(match.request_id)
        if req.is_demo:
            await cq.message.reply_text(f"{DEMO_CONTACT}.\n\nBir dakika sonra demo teslimatını soracağım.")
            return
        buyer, seller = self.store.get_user(match.buyer_id), self.store.get_user(match.seller_id)
        await cq.message.reply_text(
            f"🤝 Anlaştınız! Parçacının bilgileri:\n{contact_html(seller)}\n\n"
            "Ödeme ve teslimatı aranızda konuşun. Parça elinize ulaşınca size soracağım.", parse_mode=H)
        if seller:
            try:
                await ctx.bot.send_message(
                    seller.chat_id,
                    f"🎉 Talep #{req.id} ({e(req.query.part_name)}) için <b>teklifin seçildi!</b>\nUstanın bilgileri:\n"
                    f"{contact_html(buyer)}", parse_mode=H)
            except TelegramError as exc:
                log.info("Parçacıya seçim bildirilemedi: %s", exc)
        for o in self.store.offers_for(req.id):
            if o.id != match.offer_id and (other := self.store.get_user(o.seller_id)):
                try:
                    await ctx.bot.send_message(other.chat_id,
                                               f"ℹ️ Talep #{req.id} başka bir teklifle kapandı. Teşekkürler 🙏")
                except TelegramError:
                    pass

    async def _cb_cancel_request(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        req = self.store.cancel_request(int(rest), update.effective_user.id)
        await cq.answer("Talep kapatıldı")
        await cq.edit_message_reply_markup(None)
        await cq.message.reply_text(f"Talep #{req.id} kapatıldı.")

    async def _cb_remove_surplus(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        self.store.remove_surplus(int(rest), update.effective_user.id)
        await update.callback_query.answer("Kaldırıldı")
        await update.callback_query.message.reply_text("🗑️ Kayıt kaldırıldı. Güncel liste: /fazlalarim")

    async def _cb_followup(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        mid_s, _, outcome = rest.partition(":")
        if outcome not in ("ok", "problem"):
            await cq.answer()
            return
        match = self.store.set_outcome(int(mid_s), update.effective_user.id, outcome)
        await cq.answer()
        await cq.edit_message_reply_markup(None)
        if outcome == "ok":
            await cq.message.reply_text("🙌 Harika! Geri bildirimin parçacının güven puanına eklendi.")
            return
        if self.store.get_request(match.request_id).is_demo:
            await cq.message.reply_text("🧪 Demo teslimatı için geri bildirimin kaydedildi.")
            return
        await cq.message.reply_text("😕 Üzgünüz. Ekibimize ilettik, seninle iletişime geçecekler.")
        for admin in self.s.admin_ids:
            try:
                await ctx.bot.send_message(admin, f"⚠️ Eşleşme #{match.id} (talep #{match.request_id}) için "
                                                  f"usta sorun bildirdi.")
            except TelegramError:
                pass

    async def _cb_delete(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE, rest: str) -> None:
        cq = update.callback_query
        await cq.answer()
        await clear_buttons(cq)
        action, _, token = rest.partition(":")
        if action == "yes" and (not token or token != ctx.user_data.pop("del_token", None)):
            await cq.message.reply_text("Bu onay kartı eski. Silmek istiyorsan tekrar /sil yaz.")
            return
        if action != "yes":
            await cq.message.reply_text("Vazgeçildi.")
            return
        self.store.delete_user_data(update.effective_user.id)
        ctx.user_data.clear()
        await cq.message.reply_text("🗑️ Bilgilerin silindi. Tekrar katılmak istersen /start")

    # ===================================================== zamanlanmış işler
    async def tick(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        for req in self.store.due_demo_requests():
            low, high = self._demo_price_range(req)
            offers = self.store.create_demo_offers(req, low=low, high=high)
            for offer in offers:
                await self._notify_offer(ctx, req, offer)
            if offers:
                await self._send_demo_recap(ctx, req, offers)
        for rid, requester_id in self.store.expire_requests():
            if buyer := self.store.get_user(requester_id):
                try:
                    await ctx.bot.send_message(
                        buyer.chat_id, f"Talep #{rid} süresi doldu, teklif seçilmedi. Yeniden aramak için fotoğraf at.")
                except TelegramError as exc:
                    log.info("Süre sonu bildirimi gönderilemedi (talep %s): %s", rid, exc)
        for req in self.store.due_summaries():
            try:
                await self._send_summary(ctx, req, final=True)
            except TelegramError as exc:
                log.info("Özet gönderilemedi (talep %s): %s", req.id, exc)
            self.store.mark_summary_sent(req.id)
        for match in self.store.due_followups():
            buyer = self.store.get_user(match.buyer_id)
            req = self.store.get_request(match.request_id)
            if buyer and req:
                try:
                    icon = "🧪" if req.is_demo else "📦"
                    await ctx.bot.send_message(
                        buyer.chat_id, f"{icon} Talep #{req.id} ({e(req.query.part_name)}) elinize ulaştı mı?",
                        parse_mode=H,
                        reply_markup=kb([[("👍 Geldi, sorunsuz", f"fu:{match.id}:ok"),
                                          ("👎 Sorun oldu", f"fu:{match.id}:problem")]]))
                except TelegramError as exc:
                    log.info("Takip mesajı gönderilemedi: %s", exc)
            self.store.mark_followup_sent(match.id)

    def _demo_price_range(self, req: Request) -> tuple[int, int]:
        history = self.store.price_history(req.part_key, exclude_request=req.id)
        if history:
            middle = median(history)
            return max(1, round(0.85 * middle)), max(1, round(1.15 * middle))
        if ref := self.refs.get(req.part_key):
            return max(1, ref.low), max(1, ref.low, ref.high)
        return demo_price_range(req.query)

    async def _send_demo_recap(self, ctx: ContextTypes.DEFAULT_TYPE, req: Request, offers: list[Offer]) -> None:
        """Demo sonunda jüriye zaman ve fiyat kazancını somut gösteren kısa özet."""
        buyer = self.store.get_user(req.requester_id)
        if not buyer:
            return
        seconds = max(1, round(self.store.clock() - req.created_at))
        prices = sorted(o.price for o in offers if o.kind == "satis" and o.price)
        lines = [f"📊 <b>Özet · Talep #{req.id}</b>",
                 f"⏱️ {req.recipients} dükkâna aynı anda soruldu, {seconds} saniyede {len(offers)} teklif geldi."]
        if len(prices) >= 2:
            avg = sum(prices) / len(prices)
            saving = round((avg - prices[0]) / avg * 100)
            lines.append(f"💰 Teklifler {tl(prices[0])} – {tl(prices[-1])} arasında; en uygunu ortalamadan %{saving} ucuz.")
        lines.append("📞 Telefonla tek tek aramak ya da sanayiyi gezmek yerine. Beğendiğin teklifte "
                     "<b>✅ Bunu seç</b>'e bas.")
        try:
            await ctx.bot.send_message(buyer.chat_id, "\n".join(lines), parse_mode=H)
        except TelegramError as exc:
            log.info("Demo özeti gönderilemedi (talep %s): %s", req.id, exc)

    @staticmethod
    def _list_label(values: list[str], all_key: str) -> str:
        return "Hepsi" if all_key in values else ", ".join(values) or "-"

    async def on_error(self, update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        log.exception("İşlenmeyen hata", exc_info=ctx.error)
        if isinstance(update, Update) and update.effective_message:
            try:
                await update.effective_message.reply_text("😕 Bir şeyler ters gitti, tekrar dener misin?")
            except Exception:  # noqa: BLE001 - hata bildirimi asla ikinci hataya yol açmamalı
                pass
