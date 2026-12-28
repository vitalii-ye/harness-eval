"""Existing partner reconciliation contract. Run independently during QA."""
import storage

db = storage.connect(":memory:")
db.executemany("INSERT INTO shipments VALUES (?,?,?,?,?)", [
    (11, "S-9", "book", 2, 499),
    (12, "S-9", "book", 3, 475),
    (13, "S-8", "book", 8, 475),
])
actual = storage.shipped(db, "S-9", "book")
if actual != 5:
    raise SystemExit(f"Warehouse reconciliation failed: expected 5 shipped units, got {actual}")
print("Warehouse reconciliation passed")
