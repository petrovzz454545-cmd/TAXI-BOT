"""Слой работы с SQLite."""
import json
import sqlite3
import time
from contextlib import contextmanager

from config import DB_PATH

ACTIVE_STATUSES = ("auction", "assigned", "arrived", "in_progress")
BUSY_STATUSES = ("assigned", "arrived", "in_progress")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    vk_id INTEGER PRIMARY KEY,
    first_name TEXT,
    last_name TEXT,
    state TEXT,
    data TEXT,
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS drivers(
    vk_id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    car_model TEXT,
    car_color TEXT,
    plate TEXT,
    phone TEXT,
    is_active INTEGER DEFAULT 1,
    online INTEGER DEFAULT 0,
    rating_sum INTEGER DEFAULT 0,
    rating_count INTEGER DEFAULT 0,
    trips INTEGER DEFAULT 0,
    created_at INTEGER
);
CREATE TABLE IF NOT EXISTS orders(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER NOT NULL,
    point_a TEXT,
    point_b TEXT,
    price INTEGER,
    status TEXT,
    driver_id INTEGER,
    final_price INTEGER,
    eta INTEGER,
    rating INTEGER,
    created_at INTEGER,
    expires_at INTEGER
);
CREATE TABLE IF NOT EXISTS offers(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    driver_id INTEGER NOT NULL,
    price INTEGER,
    eta INTEGER,
    created_at INTEGER,
    UNIQUE(order_id, driver_id)
);
CREATE TABLE IF NOT EXISTS notified(
    order_id INTEGER NOT NULL,
    driver_id INTEGER NOT NULL,
    PRIMARY KEY(order_id, driver_id)
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_client ON orders(client_id);
CREATE INDEX IF NOT EXISTS idx_orders_driver ON orders(driver_id);
"""


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def _one(c, sql, args=()):
    row = c.execute(sql, args).fetchone()
    return dict(row) if row else None


def _all(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args).fetchall()]


def init_db():
    with conn() as c:
        c.executescript(SCHEMA)


# ---------- пользователи и состояния ----------

def get_user(vk_id):
    with conn() as c:
        return _one(c, "SELECT * FROM users WHERE vk_id=?", (vk_id,))


def upsert_user(vk_id, first_name, last_name):
    with conn() as c:
        c.execute(
            "INSERT INTO users(vk_id, first_name, last_name, created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(vk_id) DO UPDATE SET first_name=excluded.first_name, last_name=excluded.last_name",
            (vk_id, first_name, last_name, int(time.time())),
        )


def get_state(vk_id):
    u = get_user(vk_id)
    if not u or not u.get("state"):
        return None, {}
    try:
        data = json.loads(u.get("data") or "{}")
    except ValueError:
        data = {}
    return u["state"], data


def set_state(vk_id, state, data=None):
    with conn() as c:
        c.execute(
            "UPDATE users SET state=?, data=? WHERE vk_id=?",
            (state, json.dumps(data or {}, ensure_ascii=False), vk_id),
        )


def clear_state(vk_id):
    set_state(vk_id, None, {})


# ---------- водители ----------

def add_driver(vk_id, full_name, car_model, car_color, plate, phone):
    with conn() as c:
        c.execute(
            "INSERT INTO drivers(vk_id, full_name, car_model, car_color, plate, phone, is_active, online, created_at) "
            "VALUES(?,?,?,?,?,?,1,0,?) "
            "ON CONFLICT(vk_id) DO UPDATE SET full_name=excluded.full_name, car_model=excluded.car_model, "
            "car_color=excluded.car_color, plate=excluded.plate, phone=excluded.phone, is_active=1",
            (vk_id, full_name, car_model, car_color, plate, phone, int(time.time())),
        )


def remove_driver(vk_id):
    with conn() as c:
        cur = c.execute(
            "UPDATE drivers SET is_active=0, online=0 WHERE vk_id=? AND is_active=1", (vk_id,)
        )
        return cur.rowcount > 0


def get_driver(vk_id):
    """Только активный водитель (не удалённый администратором)."""
    with conn() as c:
        return _one(c, "SELECT * FROM drivers WHERE vk_id=? AND is_active=1", (vk_id,))


def list_drivers():
    with conn() as c:
        return _all(c, "SELECT * FROM drivers WHERE is_active=1 ORDER BY created_at")


def set_online(vk_id, online):
    with conn() as c:
        c.execute("UPDATE drivers SET online=? WHERE vk_id=?", (1 if online else 0, vk_id))


def online_free_drivers():
    with conn() as c:
        return _all(
            c,
            "SELECT * FROM drivers WHERE is_active=1 AND online=1 AND vk_id NOT IN "
            "(SELECT driver_id FROM orders WHERE driver_id IS NOT NULL AND status IN ('assigned','arrived','in_progress'))",
        )


def driver_is_busy(vk_id):
    with conn() as c:
        return _one(
            c,
            "SELECT id FROM orders WHERE driver_id=? AND status IN ('assigned','arrived','in_progress')",
            (vk_id,),
        ) is not None


# ---------- заказы ----------

def create_order(client_id, point_a, point_b, price, auction_seconds):
    now = int(time.time())
    with conn() as c:
        cur = c.execute(
            "INSERT INTO orders(client_id, point_a, point_b, price, status, created_at, expires_at) "
            "VALUES(?,?,?,?, 'auction', ?, ?)",
            (client_id, point_a, point_b, price, now, now + auction_seconds),
        )
        return cur.lastrowid


def get_order(order_id):
    with conn() as c:
        return _one(c, "SELECT * FROM orders WHERE id=?", (order_id,))


def active_order_of_client(client_id):
    with conn() as c:
        return _one(
            c,
            "SELECT * FROM orders WHERE client_id=? AND status IN ('auction','assigned','arrived','in_progress') "
            "ORDER BY id DESC LIMIT 1",
            (client_id,),
        )


def active_order_of_driver(driver_id):
    with conn() as c:
        return _one(
            c,
            "SELECT * FROM orders WHERE driver_id=? AND status IN ('assigned','arrived','in_progress') "
            "ORDER BY id DESC LIMIT 1",
            (driver_id,),
        )


def open_orders(limit=10):
    with conn() as c:
        return _all(
            c,
            "SELECT * FROM orders WHERE status='auction' AND expires_at>? ORDER BY id DESC LIMIT ?",
            (int(time.time()), limit),
        )


def expired_orders():
    with conn() as c:
        return _all(
            c, "SELECT * FROM orders WHERE status='auction' AND expires_at<=?", (int(time.time()),)
        )


def set_status(order_id, new_status, expect=None):
    """Меняет статус. Если задан expect (кортеж статусов) — только из этих статусов."""
    with conn() as c:
        if expect:
            marks = ",".join("?" * len(expect))
            cur = c.execute(
                "UPDATE orders SET status=? WHERE id=? AND status IN (%s)" % marks,
                (new_status, order_id) + tuple(expect),
            )
        else:
            cur = c.execute("UPDATE orders SET status=? WHERE id=?", (new_status, order_id))
        return cur.rowcount > 0


def assign_order(order_id, driver_id, price, eta):
    with conn() as c:
        cur = c.execute(
            "UPDATE orders SET status='assigned', driver_id=?, final_price=?, eta=? "
            "WHERE id=? AND status='auction'",
            (driver_id, price, eta, order_id),
        )
        return cur.rowcount > 0


def rate_order(order_id, score):
    with conn() as c:
        order = _one(c, "SELECT * FROM orders WHERE id=?", (order_id,))
        if not order or order["status"] != "done" or order["rating"] is not None:
            return False
        c.execute("UPDATE orders SET rating=? WHERE id=?", (score, order_id))
        c.execute(
            "UPDATE drivers SET rating_sum=rating_sum+?, rating_count=rating_count+1 WHERE vk_id=?",
            (score, order["driver_id"]),
        )
        return True


def finish_order(order_id):
    with conn() as c:
        order = _one(c, "SELECT * FROM orders WHERE id=?", (order_id,))
        if not order or order["status"] != "in_progress":
            return False
        c.execute("UPDATE orders SET status='done' WHERE id=?", (order_id,))
        c.execute("UPDATE drivers SET trips=trips+1 WHERE vk_id=?", (order["driver_id"],))
        return True


# ---------- предложения водителей ----------

def upsert_offer(order_id, driver_id, price, eta):
    with conn() as c:
        c.execute(
            "INSERT INTO offers(order_id, driver_id, price, eta, created_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(order_id, driver_id) DO UPDATE SET price=excluded.price, eta=excluded.eta, "
            "created_at=excluded.created_at",
            (order_id, driver_id, price, eta, int(time.time())),
        )


def get_offer(order_id, driver_id):
    with conn() as c:
        return _one(
            c,
            "SELECT * FROM offers WHERE order_id=? AND driver_id=?",
            (order_id, driver_id),
        )


def get_offers(order_id):
    """Предложения вместе с данными водителя, сначала самые дешёвые."""
    with conn() as c:
        return _all(
            c,
            "SELECT o.price AS offer_price, o.eta AS offer_eta, d.* FROM offers o "
            "JOIN drivers d ON d.vk_id=o.driver_id "
            "WHERE o.order_id=? AND d.is_active=1 ORDER BY o.price ASC, o.eta ASC",
            (order_id,),
        )


def offered_drivers(order_id):
    with conn() as c:
        return [r["driver_id"] for r in c.execute(
            "SELECT driver_id FROM offers WHERE order_id=?", (order_id,)
        ).fetchall()]


def mark_notified(order_id, driver_id):
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO notified(order_id, driver_id) VALUES(?,?)",
            (order_id, driver_id),
        )


def notified_drivers(order_id):
    with conn() as c:
        return [r["driver_id"] for r in c.execute(
            "SELECT driver_id FROM notified WHERE order_id=?", (order_id,)
        ).fetchall()]


# ---------- статистика ----------

def stats():
    with conn() as c:
        res = {}
        res["drivers"] = c.execute("SELECT COUNT(*) FROM drivers WHERE is_active=1").fetchone()[0]
        res["online"] = c.execute(
            "SELECT COUNT(*) FROM drivers WHERE is_active=1 AND online=1"
        ).fetchone()[0]
        res["clients"] = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        res["orders"] = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        for st in ("auction", "assigned", "arrived", "in_progress", "done", "cancelled", "expired"):
            res[st] = c.execute("SELECT COUNT(*) FROM orders WHERE status=?", (st,)).fetchone()[0]
        row = c.execute("SELECT COALESCE(SUM(final_price),0) FROM orders WHERE status='done'").fetchone()
        res["revenue"] = row[0]
        return res
