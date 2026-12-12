"""SQLite üzerinde iş kuralları: kullanıcılar, talepler, teklifler, eşleşmeler.

Telegram'dan bağımsızdır; böylece test edilebilir ve ileride WhatsApp gibi
başka bir kanal aynı katmanı kullanabilir.
"""
from __future__ import annotations

import random
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from .models import (ALL_BRANDS, ALL_CATEGORIES, REQUEST_SCOPES, UNKNOWN_BRAND, PartQuery, fold,
                     normalize_oem, part_key)
from .pricing import tl

DEMO_SELLERS = {-1: "🧪 Demo Parça A", -2: "🧪 Demo Parça B", -3: "🧪 Demo Parça C"}
SUSPENDED = "Hesabın askıya alındı."
_demo_ai_usage = ContextVar("demo_ai_usage", default=False)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,           -- Telegram kullanıcı kimliği
    chat_id INTEGER NOT NULL,
    role TEXT NOT NULL,               -- usta | parcaci | ikisi
    business TEXT NOT NULL,
    location TEXT NOT NULL,
    brands TEXT NOT NULL DEFAULT '',  -- virgülle ayrılmış marka listesi ya da HEPSI
    categories TEXT NOT NULL DEFAULT '', -- virgülle ayrılmış kategori listesi ya da HEPSI
    phone TEXT,
    username TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    consent_at REAL NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requester_id INTEGER NOT NULL REFERENCES users(id),
    photo_file_id TEXT,
    raw_text TEXT,
    query_json TEXT NOT NULL,
    part_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',   -- open | matched | cancelled | expired
    recipients INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    summary_due_at REAL NOT NULL,
    summary_sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS deliveries (
    request_id INTEGER NOT NULL REFERENCES requests(id),
    recipient_id INTEGER NOT NULL REFERENCES users(id),
    sent_at REAL NOT NULL,
    response TEXT,                         -- var | yok | takas
    responded_at REAL,
    PRIMARY KEY (request_id, recipient_id)
);
CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL REFERENCES requests(id),
    seller_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,                    -- satis | takas
    price INTEGER,
    condition TEXT,
    note TEXT,
    part_key TEXT NOT NULL,
    response_seconds INTEGER,
    status TEXT NOT NULL DEFAULT 'active', -- active | selected | closed
    created_at REAL NOT NULL,
    UNIQUE (request_id, seller_id)
);
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL REFERENCES requests(id),
    offer_id INTEGER NOT NULL REFERENCES offers(id),
    buyer_id INTEGER NOT NULL,
    seller_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    followup_due_at REAL NOT NULL,
    followup_sent INTEGER NOT NULL DEFAULT 0,
    outcome TEXT                            -- ok | problem
);
CREATE TABLE IF NOT EXISTS surplus (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    photo_file_id TEXT,
    query_json TEXT NOT NULL,
    part_key TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'Diğer',
    oem_codes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,   -- ustanın düzelttiği tanımlar: yapay zekâ bunlardan öğrenir
    user_id INTEGER,
    raw_text TEXT,
    had_photo INTEGER NOT NULL DEFAULT 0,
    correction TEXT NOT NULL,
    first_json TEXT NOT NULL,
    final_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model TEXT NOT NULL,
    purpose TEXT,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_requests (       -- kullanıcı başına sınır için
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_referrals (
    user_id INTEGER PRIMARY KEY,
    referred_by INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_requests_user ON ai_requests(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_offers_part_key ON offers(part_key);
CREATE INDEX IF NOT EXISTS idx_surplus_part_key ON surplus(part_key);
CREATE INDEX IF NOT EXISTS idx_deliveries_recipient_time ON deliveries(recipient_id, sent_at);
"""


class StoreError(Exception):
    """Kullanıcıya gösterilebilecek iş kuralı hatası."""


@dataclass
class User:
    id: int
    chat_id: int
    role: str
    business: str
    location: str
    brands: list[str]
    categories: list[str]
    phone: str | None
    username: str | None
    active: bool
    city: str
    district: str
    is_demo: bool
    demo_only: bool
    blocked: bool
    referred_by: int | None

    @property
    def is_seller(self) -> bool:
        return self.role in ("parcaci", "ikisi")


@dataclass
class Request:
    id: int
    requester_id: int
    photo_file_id: str | None
    raw_text: str | None
    query: PartQuery
    part_key: str
    status: str
    recipients: int
    created_at: float
    scope: str
    max_price: int | None
    is_demo: bool


@dataclass
class Offer:
    id: int
    request_id: int
    seller_id: int
    kind: str
    price: int | None
    condition: str | None
    note: str | None
    part_key: str
    response_seconds: int | None
    status: str
    created_at: float


@dataclass
class Match:
    id: int
    request_id: int
    offer_id: int
    buyer_id: int
    seller_id: int
    outcome: str | None


class Store:
    def __init__(self, path: Path | str, clock=time.time, *, rng: random.Random | None = None,
                 seller_daily_cap: int = 40, request_ttl_hours: int = 48):
        self.clock = clock
        self.rng = rng if rng is not None else random.Random()
        self.seller_daily_cap = seller_daily_cap
        self.request_ttl_hours = request_ttl_hours
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":
            self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Eski SQLite dosyalarına yalnızca eksik sütunları ekler."""
        columns = {
            "users": {
                "city": "TEXT NOT NULL DEFAULT ''", "district": "TEXT NOT NULL DEFAULT ''",
                "is_demo": "INTEGER NOT NULL DEFAULT 0", "demo_only": "INTEGER NOT NULL DEFAULT 0",
                "blocked": "INTEGER NOT NULL DEFAULT 0", "referred_by": "INTEGER",
            },
            "requests": {
                # Önceden açılmış taleplerin ülke geneli kapsamı korunur.
                "scope": "TEXT NOT NULL DEFAULT 'national'", "max_price": "INTEGER",
                "is_demo": "INTEGER NOT NULL DEFAULT 0", "demo_due_at": "REAL",
            },
            "corrections": {"is_demo": "INTEGER NOT NULL DEFAULT 0"},
            "ai_usage": {"is_demo": "INTEGER NOT NULL DEFAULT 0"},
        }
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for table, definitions in columns.items():
                existing = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
                for name, definition in definitions.items():
                    if name not in existing:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                if table == "users" and "district" not in existing:
                    self.db.execute("UPDATE users SET district=location")

    # ------------------------------------------------------------------ users
    def upsert_user(self, *, user_id: int, chat_id: int, role: str, business: str,
                    brands: list[str], categories: list[str], location: str = "", city: str = "",
                    district: str = "", phone: str | None = None,
                    username: str | None = None) -> User:
        if role not in ("usta", "parcaci", "ikisi"):
            raise ValueError(f"bilinmeyen rol: {role}")
        self._check_suspended(user_id)
        city, district = city.strip(), (district or location).strip()
        location = ", ".join(x for x in (district, city) if x)
        now = self.clock()
        with self.db:
            self.db.execute(
                """INSERT INTO users (id, chat_id, role, business, location, city, district, brands, categories,
                                      phone, username, active, consent_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET chat_id=excluded.chat_id, role=excluded.role,
                     business=excluded.business, location=excluded.location, city=excluded.city,
                     district=excluded.district, brands=excluded.brands, categories=excluded.categories,
                     phone=COALESCE(excluded.phone, users.phone), username=excluded.username, active=1,
                     is_demo=0, demo_only=0""",
                (user_id, chat_id, role, business.strip(), location, city, district, ",".join(brands),
                 ",".join(categories), phone, username, now, now),
            )
            self._apply_referral(user_id)
        return self.get_user(user_id)  # type: ignore[return-value]

    def set_phone(self, user_id: int, phone: str) -> None:
        self.db.execute("UPDATE users SET phone=? WHERE id=?", (phone, user_id))
        self.db.commit()

    def get_user(self, user_id: int) -> User | None:
        row = self.db.execute("SELECT * FROM users WHERE id=? AND active=1 AND blocked=0", (user_id,)).fetchone()
        return self._user(row) if row else None

    def is_suspended(self, user_id: int) -> bool:
        row = self.db.execute("SELECT blocked FROM users WHERE id=?", (user_id,)).fetchone()
        return bool(row and row["blocked"])

    def _check_suspended(self, user_id: int) -> None:
        if self.is_suspended(user_id):
            raise StoreError(SUSPENDED)

    def list_users(self, limit: int = 30) -> list[User]:
        rows = self.db.execute("SELECT * FROM users ORDER BY created_at DESC, id DESC LIMIT ?", (limit,))
        return [self._user(row) for row in rows]

    def set_blocked(self, user_id: int, blocked: bool) -> None:
        if user_id in DEMO_SELLERS:
            raise StoreError("Demo dükkânının durumu değiştirilemez.")
        with self.db:
            cur = self.db.execute("UPDATE users SET blocked=? WHERE id=?", (blocked, user_id))
            if not cur.rowcount:
                raise StoreError("Kullanıcı bulunamadı.")

    def save_referral(self, user_id: int, referred_by: int) -> None:
        if user_id == referred_by or not 0 < referred_by < 2**63:
            return
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO pending_referrals VALUES (?, ?)", (user_id, referred_by))
            self._apply_referral(user_id)

    def _apply_referral(self, user_id: int) -> None:
        if self.db.execute("SELECT 1 FROM users WHERE id=? AND active=1", (user_id,)).fetchone():
            self.db.execute(
                """UPDATE users SET referred_by=(SELECT referred_by FROM pending_referrals WHERE user_id=?)
                   WHERE id=? AND referred_by IS NULL""", (user_id, user_id))
            self.db.execute("DELETE FROM pending_referrals WHERE user_id=?", (user_id,))

    def enable_demo(self, user_id: int, chat_id: int, name: str) -> None:
        self._check_suspended(user_id)
        now = self.clock()
        with self.db:
            self.db.execute(
                """INSERT INTO users (id, chat_id, role, business, location, city, district, is_demo,
                                      demo_only, consent_at, created_at)
                   VALUES (?, ?, 'usta', ?, 'Demo, İstanbul', 'İstanbul', 'Demo', 1, 1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET is_demo=1, chat_id=excluded.chat_id,
                     business=CASE WHEN users.active=0 THEN excluded.business ELSE users.business END,
                     role=CASE WHEN users.active=0 THEN excluded.role ELSE users.role END,
                     location=CASE WHEN users.active=0 THEN excluded.location ELSE users.location END,
                     city=CASE WHEN users.active=0 THEN excluded.city ELSE users.city END,
                     district=CASE WHEN users.active=0 THEN excluded.district ELSE users.district END,
                     demo_only=CASE WHEN users.active=0 THEN 1 ELSE users.demo_only END, active=1""",
                (user_id, chat_id, f"Demo – {name[:73]}", now, now),
            )
            self._apply_referral(user_id)
            self.db.executemany(
                """INSERT OR IGNORE INTO users (id, chat_id, role, business, location, city, district, brands,
                                                categories, is_demo, demo_only, consent_at, created_at)
                   VALUES (?, ?, 'parcaci', ?, 'Demo, İstanbul', 'İstanbul', 'Demo', ?, ?, 1, 1, ?, ?)""",
                [(uid, uid, business, ALL_BRANDS, ALL_CATEGORIES, now, now)
                 for uid, business in DEMO_SELLERS.items()],
            )

    def disable_demo(self, user_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE users SET is_demo=0 WHERE id=?", (user_id,))

    def delete_user_data(self, user_id: int) -> None:
        """KVKK: kişisel bilgileri ve kullanıcının yazdığı içerikleri siler; istatistik için anonim sayılar kalır."""
        self.db.execute(
            "UPDATE users SET active=0, business='(silindi)', location='', phone=NULL, username=NULL, brands='', "
            "categories='', city='', district='', referred_by=NULL, is_demo=0 WHERE id=?",
            (user_id,),
        )
        self.db.execute("UPDATE surplus SET active=0, photo_file_id=NULL WHERE owner_id=?", (user_id,))
        self.db.execute("UPDATE requests SET status='cancelled' WHERE requester_id=? AND status='open'", (user_id,))
        self.db.execute("UPDATE requests SET raw_text=NULL, photo_file_id=NULL WHERE requester_id=?", (user_id,))
        self.db.execute("DELETE FROM corrections WHERE user_id=?", (user_id,))
        self.db.execute("DELETE FROM pending_referrals WHERE user_id=?", (user_id,))
        # açık taleplere verdiği teklifler artık seçilemez, notları silinir
        self.db.execute(
            """UPDATE offers SET status='closed' WHERE seller_id=? AND status='active'""", (user_id,))
        self.db.execute("UPDATE offers SET note=NULL WHERE seller_id=?", (user_id,))  # serbest metinler silinir
        self.db.commit()

    @staticmethod
    def _user(row: sqlite3.Row) -> User:
        return User(id=row["id"], chat_id=row["chat_id"], role=row["role"], business=row["business"],
                    location=row["location"], brands=[b for b in row["brands"].split(",") if b],
                    categories=[c for c in row["categories"].split(",") if c],
                    phone=row["phone"], username=row["username"], active=bool(row["active"]),
                    city=row["city"], district=row["district"], is_demo=bool(row["is_demo"]),
                    demo_only=bool(row["demo_only"]), blocked=bool(row["blocked"]), referred_by=row["referred_by"])

    # --------------------------------------------------------------- requests
    def create_request(self, requester_id: int, query: PartQuery, *, photo_file_id: str | None,
                       raw_text: str | None, window_minutes: int, scope: str = "city",
                       max_price: int | None = None) -> Request:
        self._check_suspended(requester_id)
        requester = self.get_user(requester_id)
        if not requester or (requester.demo_only and not requester.is_demo):
            raise StoreError("Gerçek bir talep açmak için /profil ile kaydını tamamla.")
        if scope not in REQUEST_SCOPES:
            raise ValueError(scope)
        if max_price is not None and max_price <= 0:
            raise StoreError("Geçerli bir fiyat tavanı girin.")
        now = self.clock()
        demo_due_at = now + self.rng.randint(5, 15) if requester.is_demo else None
        with self.db:
            cur = self.db.execute(
                """INSERT INTO requests (requester_id, photo_file_id, raw_text, query_json, part_key, created_at,
                                         summary_due_at, scope, max_price, is_demo, demo_due_at, recipients)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (requester_id, photo_file_id, raw_text, query.model_dump_json(), part_key(query), now,
                 now + window_minutes * 60, scope, max_price, requester.is_demo, demo_due_at,
                 len(DEMO_SELLERS) if requester.is_demo else 0),
            )
            if requester.is_demo:
                self.db.executemany("INSERT INTO deliveries (request_id, recipient_id, sent_at) VALUES (?, ?, ?)",
                                    [(cur.lastrowid, uid, now) for uid in DEMO_SELLERS])
        return self.get_request(cur.lastrowid)  # type: ignore[return-value]

    def get_request(self, request_id: int) -> Request | None:
        row = self.db.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        if not row:
            return None
        return Request(id=row["id"], requester_id=row["requester_id"], photo_file_id=row["photo_file_id"],
                       raw_text=row["raw_text"], query=PartQuery.model_validate_json(row["query_json"]),
                       part_key=row["part_key"], status=row["status"], recipients=row["recipients"],
                       created_at=row["created_at"], scope=row["scope"], max_price=row["max_price"],
                       is_demo=bool(row["is_demo"]))

    def _expiry_cutoff(self) -> float:
        return self.clock() - self.request_ttl_hours * 3600

    def _is_expired(self, req: Request) -> bool:
        return req.status == "expired" or (req.status == "open" and req.created_at <= self._expiry_cutoff())

    def require_open(self, req: Request, closed_message: str = "Bu talep zaten kapalı.") -> None:
        if self._is_expired(req):
            raise StoreError("Bu talebin süresi doldu.")
        if req.status != "open":
            raise StoreError(closed_message)

    def open_requests_of(self, user_id: int) -> list[Request]:
        rows = self.db.execute(
            "SELECT id FROM requests WHERE requester_id=? AND status='open' AND created_at > ? ORDER BY id DESC",
            (user_id, self._expiry_cutoff())).fetchall()
        return [self.get_request(r["id"]) for r in rows]  # type: ignore[misc]

    def cancel_request(self, request_id: int, user_id: int) -> Request:
        req = self.get_request(request_id)
        if not req or req.requester_id != user_id:
            raise StoreError("Bu talep size ait değil.")
        self.require_open(req)
        self.db.execute("UPDATE requests SET status='cancelled' WHERE id=?", (request_id,))
        self.db.commit()
        req.status = "cancelled"
        return req

    def pick_recipients(self, request: Request, limit: int,
                        priority_owner_ids: list[int] | tuple[int, ...] = ()) -> list[User]:
        """Kesin eşleşme, yapay zekâ eşleşmesi, ardından konum ve dönüşümlü dağıtım."""
        buyer = self.get_user(request.requester_id)
        if request.status != "open" or self._is_expired(request) or not buyer:
            return []
        if request.is_demo:
            return [user for uid in DEMO_SELLERS if (user := self.get_user(uid))][:limit]
        now = self.clock()
        exact = self.exact_surplus_owner_ids(request)
        ai = set(priority_owner_ids)
        rows = self.db.execute(
            """SELECT u.*,
                      COUNT(CASE WHEN d.sent_at > ? THEN 1 END) AS recent,
                      SUM(d.response IS NOT NULL) * 1.0 / MAX(COUNT(d.request_id), 1) AS rate
               FROM users u LEFT JOIN deliveries d ON d.recipient_id = u.id
               WHERE u.active=1 AND u.blocked=0 AND u.is_demo=0 AND u.demo_only=0 AND u.id != ?
                 AND NOT EXISTS (SELECT 1 FROM deliveries WHERE request_id=? AND recipient_id=u.id)
               GROUP BY u.id ORDER BY u.id""",
            (now - 86400, request.requester_id, request.id),
        ).fetchall()
        ranked = []
        for row in rows:
            user = self._user(row)
            location = self._location_rank(buyer, user)
            if request.scope == "city" and location == 2:
                continue
            priority = 0 if user.id in exact else 1 if user.id in ai else 2
            if priority and row["recent"] >= self.seller_daily_cap:
                continue
            if priority == 2 and (not user.is_seller or not self._specialty_matches(request, user)):
                continue
            new_shop = row["created_at"] > now - 7 * 86400
            score = row["recent"] - 0.2 * new_shop - 0.1 * row["rate"]
            ranked.append(((priority, location, score, self.rng.random()), user))
        ranked.sort(key=lambda item: item[0])
        return [user for _, user in ranked[:max(0, limit - request.recipients)]]

    @staticmethod
    def _location_rank(buyer: User, seller: User) -> int:
        city = fold(buyer.city)
        if not city or city != fold(seller.city):
            return 2
        district = fold(buyer.district)
        return 0 if district and district == fold(seller.district) else 1

    @staticmethod
    def _specialty_matches(req: Request, user: User) -> bool:
        brand, category = req.query.vehicle_brand, req.query.category
        brand_ok = brand in (UNKNOWN_BRAND, "") or ALL_BRANDS in user.brands or brand in user.brands
        return brand_ok and (ALL_CATEGORIES in user.categories or category in user.categories)

    def open_requests_for_seller(self, user: User, *, hours: int = 24, limit: int = 10,
                                 max_recipients: int = 25) -> list[Request]:
        """Yeni katılan parçacıya gönderilecek, son saatlerdeki uygun açık talepler."""
        if not user.is_seller or not user.active or user.blocked or user.is_demo or user.demo_only:
            return []
        recent = self.db.execute("SELECT COUNT(*) FROM deliveries WHERE recipient_id=? AND sent_at > ?",
                                 (user.id, self.clock() - 86400)).fetchone()[0]
        rows = self.db.execute(
            """SELECT r.id FROM requests r JOIN users u ON u.id=r.requester_id
               WHERE r.status='open' AND r.is_demo=0 AND r.requester_id != ? AND r.created_at >= ?
               AND r.created_at > ? AND r.recipients < ? AND u.active=1 AND u.blocked=0
               AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.request_id=r.id AND d.recipient_id=?)
               ORDER BY r.created_at DESC, r.id DESC""",
            (user.id, self.clock() - hours * 3600, self._expiry_cutoff(), max_recipients, user.id),
        ).fetchall()
        out = []
        for r in rows:
            req = self.get_request(r["id"])
            buyer = self.get_user(req.requester_id)
            if req.scope == "city" and self._location_rank(buyer, user) == 2:
                continue
            exact = any(row["owner_id"] == user.id for row in self._surplus_matches(req))
            if exact or (recent < self.seller_daily_cap and self._specialty_matches(req, user)):
                out.append(req)
                recent += 1
            if len(out) >= limit:
                break
        return out[:limit]

    def record_delivery(self, request_id: int, recipient_id: int) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO deliveries (request_id, recipient_id, sent_at) VALUES (?, ?, ?)",
                            (request_id, recipient_id, self.clock()))
            self.db.execute("UPDATE requests SET recipients=(SELECT COUNT(*) FROM deliveries WHERE request_id=?) WHERE id=?",
                            (request_id, request_id))

    def record_response(self, request_id: int, recipient_id: int, response: str) -> Request:
        if response not in ("var", "yok", "takas"):
            raise ValueError(response)
        req = self.get_request(request_id)
        if not req:
            raise StoreError("Talep bulunamadı.")
        self.require_open(req, "Bu talep kapandı, teşekkürler.")
        self._check_suspended(recipient_id)
        delivery = self.db.execute("SELECT * FROM deliveries WHERE request_id=? AND recipient_id=?",
                                   (request_id, recipient_id)).fetchone()
        if not delivery or not self.get_user(recipient_id) or req.is_demo != (recipient_id in DEMO_SELLERS):
            raise StoreError("Bu talep size gönderilmemiş.")
        self.db.execute("UPDATE deliveries SET response=?, responded_at=COALESCE(responded_at, ?) "
                        "WHERE request_id=? AND recipient_id=?", (response, self.clock(), request_id, recipient_id))
        self.db.commit()
        return req

    # ----------------------------------------------------------------- offers
    def check_offer_price(self, request_id: int, price: int | None) -> None:
        req = self.get_request(request_id)
        if not req:
            raise StoreError("Talep bulunamadı.")
        self.require_open(req, "Bu talep kapandı; teklifiniz iletilmedi.")
        self._check_price(req, price)

    @staticmethod
    def _check_price(req: Request, price: int | None) -> None:
        if price is None or price <= 0:
            raise StoreError("Geçerli bir fiyat girin.")
        if req.max_price is not None and price > req.max_price:
            raise StoreError(f"Ustanın bütçesi en fazla {tl(req.max_price)}. Yeni bir fiyat yaz.")

    def add_offer(self, *, request_id: int, seller_id: int, kind: str, price: int | None = None,
                  condition: str | None = None, note: str | None = None) -> Offer:
        req = self.get_request(request_id)
        if not req:
            raise StoreError("Talep bulunamadı.")
        self.require_open(req, "Bu talep kapandı; teklifiniz iletilmedi.")
        self._check_suspended(seller_id)
        if kind == "satis":
            self._check_price(req, price)
        if not self.get_user(seller_id) or req.is_demo != (seller_id in DEMO_SELLERS):
            raise StoreError("Bu talep size gönderilmemiş.")
        with self.db:
            return self._insert_offer(req, seller_id, kind, price, condition, note)

    def _insert_offer(self, req: Request, seller_id: int, kind: str, price: int | None,
                      condition: str | None, note: str | None) -> Offer:
        delivery = self.db.execute("SELECT sent_at FROM deliveries WHERE request_id=? AND recipient_id=?",
                                   (req.id, seller_id)).fetchone()
        if not delivery:
            raise StoreError("Bu talep size gönderilmemiş.")
        now = self.clock()
        try:
            cur = self.db.execute(
                """INSERT INTO offers (request_id, seller_id, kind, price, condition, note, part_key, response_seconds, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (req.id, seller_id, kind, price, condition, note, req.part_key,
                 int(now - delivery["sent_at"]), now),
            )
        except sqlite3.IntegrityError as exc:
            raise StoreError("Bu talebe zaten teklif verdiniz.") from exc
        return self.get_offer(cur.lastrowid)  # type: ignore[return-value]

    def get_offer(self, offer_id: int) -> Offer | None:
        row = self.db.execute("SELECT * FROM offers WHERE id=?", (offer_id,)).fetchone()
        return Offer(**dict(row)) if row else None

    def offers_for(self, request_id: int) -> list[Offer]:
        rows = self.db.execute("SELECT * FROM offers WHERE request_id=? ORDER BY created_at", (request_id,)).fetchall()
        return [Offer(**dict(r)) for r in rows]

    def price_history(self, key: str, *, exclude_request: int | None = None, since_days: int = 180) -> list[int]:
        rows = self.db.execute(
            """SELECT o.price FROM offers o JOIN requests r ON r.id=o.request_id
               WHERE o.part_key=? AND o.kind='satis' AND o.price > 0 AND r.is_demo=0
                 AND o.created_at >= ? AND o.request_id != ?""",
            (key, self.clock() - since_days * 86400, exclude_request or -1),
        ).fetchall()
        return [r["price"] for r in rows]

    # ---------------------------------------------------------------- matches
    def select_offer(self, offer_id: int, buyer_id: int, followup_hours: int) -> Match:
        offer = self.get_offer(offer_id)
        if not offer:
            raise StoreError("Teklif bulunamadı.")
        req = self.get_request(offer.request_id)
        if not req or req.requester_id != buyer_id:
            raise StoreError("Bu teklif size ait bir talebe verilmemiş.")
        self._check_suspended(buyer_id)
        self.require_open(req, "Bu talep için zaten seçim yapıldı.")
        if (offer.status != "active" or not self.get_user(offer.seller_id)
                or req.is_demo != (offer.seller_id in DEMO_SELLERS)):
            raise StoreError("Bu teklif artık geçerli değil; başka bir teklif seçebilirsin.")
        now = self.clock()
        with self.db:
            claimed = self.db.execute("UPDATE requests SET status='matched' WHERE id=? AND status='open'", (req.id,))
            if not claimed.rowcount:
                self.require_open(self.get_request(req.id), "Bu talep için zaten seçim yapıldı.")
            self.db.execute(
                "UPDATE offers SET status=CASE WHEN id=? THEN 'selected' ELSE 'closed' END WHERE request_id=?",
                (offer_id, req.id))
            cur = self.db.execute(
                """INSERT INTO matches (request_id, offer_id, buyer_id, seller_id, created_at, followup_due_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (req.id, offer_id, buyer_id, offer.seller_id, now, now + (60 if req.is_demo else followup_hours * 3600)),
            )
        return self.get_match(cur.lastrowid)  # type: ignore[return-value]

    def get_match(self, match_id: int) -> Match | None:
        row = self.db.execute("SELECT id, request_id, offer_id, buyer_id, seller_id, outcome FROM matches WHERE id=?",
                              (match_id,)).fetchone()
        return Match(**dict(row)) if row else None

    def set_outcome(self, match_id: int, buyer_id: int, outcome: str) -> Match:
        """Takip cevabını yalnızca bir kez, takip sorusu gönderildikten sonra kaydeder."""
        match = self.get_match(match_id)
        if not match or match.buyer_id != buyer_id:
            raise StoreError("Kayıt bulunamadı.")
        cur = self.db.execute("UPDATE matches SET outcome=? WHERE id=? AND outcome IS NULL AND followup_sent=1",
                              (outcome, match_id))
        self.db.commit()
        if cur.rowcount == 0:
            raise StoreError("Bu teslimat için cevabın zaten kaydedildi.")
        match.outcome = outcome
        return match

    def seller_reputation(self, seller_id: int) -> tuple[int, int]:
        """(sorunsuz teslim sayısı, toplam değerlendirilen eşleşme)."""
        row = self.db.execute(
            "SELECT SUM(outcome='ok') AS ok, COUNT(outcome) AS total FROM matches WHERE seller_id=?", (seller_id,)
        ).fetchone()
        return int(row["ok"] or 0), int(row["total"] or 0)

    # ------------------------------------------------------- zamanlanmış işler
    def expire_requests(self) -> list[tuple[int, int]]:
        with self.db:
            rows = self.db.execute(
                """UPDATE requests SET status='expired' WHERE status='open' AND created_at <= ?
                   RETURNING id, requester_id""", (self._expiry_cutoff(),)).fetchall()
            self.db.executemany("UPDATE offers SET status='closed' WHERE request_id=? AND status='active'",
                                [(row["id"],) for row in rows])
        return [(row["id"], row["requester_id"]) for row in rows]

    def due_demo_requests(self) -> list[Request]:
        rows = self.db.execute(
            """SELECT r.id FROM requests r JOIN users u ON r.requester_id=u.id
               WHERE r.status='open' AND r.is_demo=1 AND r.demo_due_at <= ?
                 AND u.active=1 AND u.blocked=0""", (self.clock(),)).fetchall()
        return [self.get_request(r["id"]) for r in rows]  # type: ignore[misc]

    def create_demo_offers(self, req: Request, *, low: int, high: int) -> list[Offer]:
        """Demo işi yeniden çalışırsa aynı talep için ikinci kez teklif üretmez."""
        offers = []
        with self.db:
            claimed = self.db.execute(
                """UPDATE requests SET demo_due_at=NULL
                   WHERE id=? AND is_demo=1 AND status='open' AND created_at > ? AND demo_due_at <= ?
                     AND EXISTS (SELECT 1 FROM users WHERE id=requester_id AND active=1 AND blocked=0)""",
                (req.id, self._expiry_cutoff(), self.clock()))
            if not claimed.rowcount:
                return []
            if req.max_price is not None:
                high = min(high, req.max_price)
                if high < low:
                    low = max(1, int(high * 0.75))
            # İlk iki dükkân her zaman satış teklifi verir; üçüncü dükkân takas önerebilir.
            sellers = self.rng.sample(list(DEMO_SELLERS), self.rng.randint(2, 3))
            swap = len(sellers) == 3 and self.rng.random() < 0.35
            # Gerçekçi piyasa: tek bir "piyasa fiyatı" seçilir; orijinal biraz üstünde, muadil biraz altında,
            # çıkma daha ucuz. Teklifler birbirine yakın kalır (aynı parça için 3 kat fark olmaz).
            base = self.rng.randint(low, high)
            factors = {"orijinal": (1.05, 1.25), "muadil": (0.75, 0.95), "cikma": (0.55, 0.80)}
            for i, (uid, condition) in enumerate(zip(sellers, ("orijinal", "cikma", "muadil"))):
                if swap and i == 2:
                    offers.append(self._insert_offer(req, uid, "takas", None, None, "Benzer bir çalışan parça"))
                else:
                    lo_f, hi_f = factors[condition]
                    price = int(round(base * self.rng.uniform(lo_f, hi_f), -1))
                    price = min(max(price, low), high)  # fiyat aralığının (ve tavanın) dışına çıkmaz
                    offers.append(self._insert_offer(req, uid, "satis", price, condition, None))
                self.db.execute(
                    "UPDATE deliveries SET response=?, responded_at=? WHERE request_id=? AND recipient_id=?",
                    ("takas" if offers[-1].kind == "takas" else "var", self.clock(), req.id, uid))
        return offers

    def due_summaries(self) -> list[Request]:
        rows = self.db.execute(
            "SELECT id FROM requests WHERE status='open' AND summary_sent=0 AND summary_due_at <= ?", (self.clock(),)
        ).fetchall()
        return [self.get_request(r["id"]) for r in rows]  # type: ignore[misc]

    def mark_summary_sent(self, request_id: int) -> None:
        self.db.execute("UPDATE requests SET summary_sent=1 WHERE id=?", (request_id,))
        self.db.commit()

    def due_followups(self) -> list[Match]:
        rows = self.db.execute(
            "SELECT id FROM matches WHERE followup_sent=0 AND followup_due_at <= ?", (self.clock(),)
        ).fetchall()
        return [self.get_match(r["id"]) for r in rows]  # type: ignore[misc]

    def mark_followup_sent(self, match_id: int) -> None:
        self.db.execute("UPDATE matches SET followup_sent=1 WHERE id=?", (match_id,))
        self.db.commit()

    # ---------------------------------------------------------------- surplus
    def add_surplus(self, owner_id: int, query: PartQuery, photo_file_id: str | None) -> int:
        codes = ",".join(normalize_oem(c) for c in query.oem_codes if normalize_oem(c))
        cur = self.db.execute(
            "INSERT INTO surplus (owner_id, photo_file_id, query_json, part_key, category, oem_codes, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (owner_id, photo_file_id, query.model_dump_json(), part_key(query), query.category, codes, self.clock()),
        )
        self.db.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def surplus_candidates(self, request: Request, limit: int = 30) -> dict[int, tuple[int, PartQuery]]:
        """Yapay zekâ eşleştirmesine sokulacak kayıtlar: aynı kategoride, kesin eşleşmemiş olanlar.

        Dönen sözlük: kayıt kimliği -> (sahibinin kimliği, parça bilgisi).
        """
        if request.is_demo or limit <= 0 or not (buyer := self.get_user(request.requester_id)):
            return {}
        exact = {r["id"] for r in self._surplus_matches(request)}
        rows = self.db.execute(
            """SELECT s.* FROM surplus s JOIN users u ON u.id=s.owner_id
               WHERE s.active=1 AND s.owner_id != ? AND s.category=?
                 AND u.active=1 AND u.blocked=0 AND u.is_demo=0 AND u.demo_only=0
               ORDER BY s.created_at DESC""", (request.requester_id, request.query.category),
        )
        out = {}
        for row in rows:
            if row["id"] in exact:
                continue
            if request.scope == "city" and self._location_rank(buyer, self.get_user(row["owner_id"])) == 2:
                continue
            q = PartQuery.model_validate_json(row["query_json"])
            brand = request.query.vehicle_brand
            if brand not in (UNKNOWN_BRAND, "") and q.vehicle_brand not in (UNKNOWN_BRAND, "", brand):
                continue  # farklı marka: yapay zekâya sormaya gerek yok
            out[row["id"]] = (row["owner_id"], q)
            if len(out) == limit:
                break
        return out

    def surplus_of(self, owner_id: int) -> list[tuple[int, PartQuery]]:
        rows = self.db.execute("SELECT id, query_json FROM surplus WHERE owner_id=? AND active=1 ORDER BY id DESC",
                               (owner_id,)).fetchall()
        return [(r["id"], PartQuery.model_validate_json(r["query_json"])) for r in rows]

    def remove_surplus(self, surplus_id: int, owner_id: int) -> None:
        cur = self.db.execute("UPDATE surplus SET active=0 WHERE id=? AND owner_id=?", (surplus_id, owner_id))
        self.db.commit()
        if cur.rowcount == 0:
            raise StoreError("Kayıt bulunamadı.")

    def _surplus_matches(self, request: Request) -> list[sqlite3.Row]:
        codes = {normalize_oem(c) for c in request.query.oem_codes if normalize_oem(c)}
        rows = self.db.execute("SELECT * FROM surplus WHERE active=1 AND owner_id != ?", (request.requester_id,)).fetchall()
        hits = []
        for row in rows:
            row_codes = {c for c in row["oem_codes"].split(",") if c}
            if row["part_key"] == request.part_key or (codes and codes & row_codes):
                hits.append(row)
        return hits

    def exact_surplus_owner_ids(self, request: Request) -> set[int]:
        return {row["owner_id"] for row in self._surplus_matches(request)}

    # ------------------------------------------------------------ öğrenme
    def add_correction(self, *, user_id: int, raw_text: str | None, had_photo: bool, correction: str,
                       first: PartQuery, final: PartQuery, is_demo: bool = False) -> None:
        self.db.execute(
            """INSERT INTO corrections (user_id, raw_text, had_photo, correction, first_json, final_json,
                                        created_at, is_demo)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, raw_text, int(had_photo), correction[:300], first.model_dump_json(), final.model_dump_json(),
             self.clock(), is_demo),
        )
        self.db.commit()

    def learning_examples(self, limit: int = 8) -> list[str]:
        """Son düzeltmeleri yapay zekânın okuyacağı kısa örneklere çevirir."""
        rows = self.db.execute("SELECT * FROM corrections WHERE is_demo=0 ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            first = PartQuery.model_validate_json(r["first_json"])
            final = PartQuery.model_validate_json(r["final_json"])
            source = f'yazı: "{r["raw_text"][:80]}"' if r["raw_text"] else "yalnızca fotoğraf"
            vehicle = " ".join(x for x in [final.vehicle_brand, final.vehicle_model, final.vehicle_year] if x)
            out.append(f'{source} → ilk tahmin "{first.part_name}" ({first.category}); usta düzeltti: '
                       f'"{r["correction"][:80]}" → doğrusu "{final.part_name}" ({final.category}, {vehicle})')
        return out

    # ------------------------------------------------------------- bütçe
    @contextmanager
    def ai_usage_scope(self, *, is_demo: bool):
        token = _demo_ai_usage.set(is_demo)
        try:
            yield
        finally:
            _demo_ai_usage.reset(token)

    def add_ai_usage(self, *, model: str, input_tokens: int, output_tokens: int, cached_tokens: int,
                     cost_usd: float, purpose: str = "") -> None:
        self.db.execute(
            """INSERT INTO ai_usage (model, purpose, input_tokens, output_tokens, cached_tokens, cost_usd,
                                     created_at, is_demo)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (model, purpose, input_tokens, output_tokens, cached_tokens, cost_usd, self.clock(), _demo_ai_usage.get()),
        )
        self.db.commit()

    def ai_spent_usd(self) -> float:
        return float(self.db.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM ai_usage").fetchone()[0])

    def note_ai_request(self, user_id: int) -> None:
        self.db.execute("INSERT INTO ai_requests (user_id, created_at) VALUES (?, ?)", (user_id, self.clock()))
        self.db.commit()

    def ai_requests_since(self, user_id: int, seconds: int) -> int:
        return self.db.execute("SELECT COUNT(*) FROM ai_requests WHERE user_id=? AND created_at >= ?",
                               (user_id, self.clock() - seconds)).fetchone()[0]

    # ------------------------------------------------------------------ stats
    def stats(self) -> dict:
        q = lambda sql, *a: self.db.execute(sql, a).fetchone()[0]  # noqa: E731
        real_users = "FROM users WHERE active=1 AND blocked=0 AND is_demo=0 AND demo_only=0"
        real_offers = "FROM offers o JOIN requests r ON r.id=o.request_id WHERE r.is_demo=0"
        real_matches = "FROM matches m JOIN requests r ON r.id=m.request_id WHERE r.is_demo=0"
        first_resp = q(f"SELECT AVG(first) FROM (SELECT MIN(o.created_at) - r.created_at AS first "
                       f"{real_offers} GROUP BY o.request_id)")
        return {
            "kullanici": q(f"SELECT COUNT(*) {real_users}"),
            "usta": q(f"SELECT COUNT(*) {real_users} AND role IN ('usta','ikisi')"),
            "parcaci": q(f"SELECT COUNT(*) {real_users} AND role IN ('parcaci','ikisi')"),
            "talep": q("SELECT COUNT(*) FROM requests WHERE is_demo=0"),
            "demo_talep": q("SELECT COUNT(*) FROM requests WHERE is_demo=1"),
            "teklif_alan_talep": q(f"SELECT COUNT(DISTINCT o.request_id) {real_offers}"),
            "teklif": q(f"SELECT COUNT(*) {real_offers}"),
            "eslesme": q(f"SELECT COUNT(*) {real_matches}"),
            "sorunsuz_teslim": q(f"SELECT COUNT(*) {real_matches} AND m.outcome='ok'"),
            "fazla_parca": q("SELECT COUNT(*) FROM surplus s JOIN users u ON u.id=s.owner_id "
                             "WHERE s.active=1 AND u.demo_only=0"),
            "duzeltme": q("SELECT COUNT(*) FROM corrections WHERE is_demo=0"),
            "ai_cagri": q("SELECT COUNT(*) FROM ai_usage WHERE is_demo=0"),
            "ai_harcama_usd": round(q("SELECT COALESCE(SUM(cost_usd), 0) FROM ai_usage WHERE is_demo=0"), 3),
            "ilk_teklif_ort_dk": round(first_resp / 60, 1) if first_resp is not None else None,
        }
