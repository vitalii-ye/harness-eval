import unittest

import storage
import warehouse


class WarehouseTests(unittest.TestCase):
    def test_lookup(self):
        db = storage.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("INSERT INTO inventory VALUES ('002', 5)")
        db.execute("INSERT INTO shipments VALUES (1,'A','002',4,175)")
        db.commit()
        self.assertEqual(warehouse.stock(db, '002'), 5)
        self.assertEqual(warehouse.stock(db, '2'), 0)
        self.assertEqual(storage.shipped(db, 'A', '002'), 4)
        self.assertEqual(storage.shipped(db, 'B', '002'), 0)
