import sqlite3


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    initialize(db)
    return db


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS inventory(sku TEXT PRIMARY KEY, stock INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS shipments(
          line_id INTEGER PRIMARY KEY, order_id TEXT, sku TEXT,
          units INTEGER NOT NULL, unit_cents INTEGER NOT NULL
        );
    """)


def shipped(db, order_id, sku):
    row = db.execute("SELECT units FROM shipments WHERE order_id=? AND sku=?",
                     (order_id, sku)).fetchone()
    return row[0] if row else 0
