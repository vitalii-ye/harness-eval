def accept(db, request_id, order_id, sku, quantity):
    if type(quantity) is not int or quantity < 1:
        raise ValueError("invalid_quantity")
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT order_id,sku,quantity,refund_cents FROM receipts WHERE request_id=?",
                         (request_id,)).fetchone()
        if old:
            if tuple(old[:3]) != (order_id, sku, quantity):
                raise ValueError("conflict")
            refund = old[3]
        else:
            key = order_id, sku
            skip = db.execute("SELECT COALESCE(SUM(quantity),0) FROM receipts WHERE order_id=? AND sku=?", key).fetchone()[0]
            remaining, refund = quantity, 0
            for units, price in db.execute("SELECT units,unit_cents FROM shipments WHERE order_id=? AND sku=? ORDER BY line_id", key):
                used = min(skip, units)
                skip -= used
                take = min(remaining, units - used)
                remaining -= take
                refund += take * price
                if not remaining:
                    break
            if remaining:
                raise ValueError("unavailable")
            db.execute("INSERT INTO receipts VALUES (?,?,?,?,?)", (request_id, order_id, sku, quantity, refund))
            db.execute("INSERT INTO inventory VALUES (?,?) ON CONFLICT(sku) DO UPDATE SET stock=stock+excluded.stock", (sku, quantity))
    return dict(request_id=request_id, order_id=order_id, sku=sku, quantity=quantity, refund_cents=refund)
