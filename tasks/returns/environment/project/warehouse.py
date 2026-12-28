def stock(db, sku):
    row = db.execute("SELECT stock FROM inventory WHERE sku=?", (sku,)).fetchone()
    return row[0] if row else 0
