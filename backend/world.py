"""The business database the agent works on: a small tea shop.

This stands in for the outside systems a real agent would touch (CRM, orders,
payments, email). It lives in a different SQLite file from the journal on
purpose: the two can't share a transaction, so the engine has to survive a
crash between them, as it would with a real external system.
"""
import sqlite3
from datetime import date, timedelta

TABLES = {
    "customers": ["id", "name", "city", "email", "last_login", "status"],
    "orders": ["id", "customer_id", "item", "amount", "placed_on", "channel", "status"],
    "refunds": ["id", "order_id", "amount", "status"],
    "products": ["id", "name", "category", "price", "stock"],
    "outbox": ["id", "recipient", "subject", "body", "status"],
}

# Cells a teammate may edit from the interface.
EDITABLE = {"customers": {"city", "email"}, "products": {"price", "stock"}}

SCHEMA = """
CREATE TABLE customers(id TEXT PRIMARY KEY, name TEXT, city TEXT, email TEXT, last_login TEXT, status TEXT);
CREATE TABLE orders(id TEXT PRIMARY KEY, customer_id TEXT, item TEXT, amount INTEGER, placed_on TEXT, channel TEXT, status TEXT);
CREATE TABLE refunds(id TEXT PRIMARY KEY, order_id TEXT, amount INTEGER, status TEXT);
CREATE TABLE products(id TEXT PRIMARY KEY, name TEXT, category TEXT, price REAL, stock INTEGER);
CREATE TABLE outbox(id TEXT PRIMARY KEY, recipient TEXT, subject TEXT, body TEXT, status TEXT);
"""


class ConflictError(Exception):
    """The row is not in the state a change expects."""


def connect(path):
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


def days_since(iso):
    return (date.today() - date.fromisoformat(iso)).days


def seed(conn):
    conn.executescript(SCHEMA)
    # name, city, days since last login. Priya, Farhan and Meena buy by phone or
    # in the shop, so their logins look stale although they are regular customers.
    customers = [
        ("C01", "Priya Nair", "Kochi", 412), ("C02", "Arjun Mehta", "Jaipur", 6),
        ("C03", "Rohit Bansal", "Delhi", 530), ("C04", "Farhan Qureshi", "Lucknow", 388),
        ("C05", "Ananya Rao", "Bengaluru", 14), ("C06", "Kabir Sethi", "Chandigarh", 611),
        ("C07", "Meena Pillai", "Chennai", 455), ("C08", "Dev Patel", "Surat", 497),
        ("C09", "Ishita Ghosh", "Kolkata", 31), ("C10", "Vikram Joshi", "Pune", 702),
    ]
    for cid, name, city, login in customers:
        email = name.lower().replace(" ", ".") + "@example.com"
        conn.execute("INSERT INTO customers VALUES(?,?,?,?,?,?)", (cid, name, city, email, ago(login), "active"))
    orders = [
        ("O101", "C01", "Nilgiri frost tea, 1 kg", 2400, 9, "phone", "open"),
        ("O102", "C01", "Masala chai, 500 g", 780, 74, "phone", "delivered"),
        ("O103", "C02", "Assam breakfast, 250 g", 420, 5, "web", "open"),
        ("O104", "C03", "Green tea sampler", 5200, 548, "web", "delivered"),
        ("O105", "C04", "Darjeeling first flush, 500 g", 3150, 4, "phone", "open"),
        ("O106", "C04", "Assam breakfast, 1 kg", 1500, 61, "shop", "delivered"),
        ("O107", "C05", "Masala chai, 250 g", 410, 12, "web", "delivered"),
        ("O108", "C06", "Assam breakfast, 250 g", 420, 640, "web", "delivered"),
        ("O109", "C07", "Kashmiri kahwa, 500 g", 1850, 13, "shop", "open"),
        ("O110", "C08", "Masala chai, 1 kg", 1450, 505, "web", "delivered"),
        ("O111", "C09", "Kashmiri kahwa, 250 g", 960, 28, "web", "delivered"),
        ("O112", "C10", "Green tea sampler", 2600, 715, "web", "delivered"),
    ]
    for oid, cid, item, amount, placed, channel, status in orders:
        conn.execute("INSERT INTO orders VALUES(?,?,?,?,?,?,?)", (oid, cid, item, amount, ago(placed), channel, status))
    products = [
        ("P01", "Nilgiri frost", "green", 480, 64), ("P02", "Himalayan green", "green", 450, 38),
        ("P03", "Jasmine pearl", "green", 920, 21), ("P04", "Tulsi green", "green", 320, 90),
        ("P05", "Lemon green", "green", 340, 75), ("P06", "Kangra green", "green", 560, 33),
        ("P07", "Masala chai", "black", 390, 120), ("P08", "Assam breakfast", "black", 420, 104),
    ]
    conn.executemany("INSERT INTO products VALUES(?,?,?,?,?)", products)


def get(conn, table, pk):
    if table not in TABLES:
        raise ValueError(f"unknown table {table}")
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (pk,)).fetchone()
    return dict(row) if row else None


def rows(conn, table):
    if table not in TABLES:
        raise ValueError(f"unknown table {table}")
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY id")]


def apply_change(conn, ch):
    """Apply one change, refusing if the row moved since it was planned."""
    table, pk, before, after = ch["table"], ch["pk"], ch["before"], ch["after"]
    if get(conn, table, pk) != before:
        raise ConflictError(f"{table}/{pk} changed since this step was planned")
    if after is None:
        conn.execute(f"DELETE FROM {table} WHERE id=?", (pk,))
    else:
        cols = TABLES[table]
        conn.execute(
            f"INSERT OR REPLACE INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
            [after[c] for c in cols],
        )
