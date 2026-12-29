"""Black-box checks independent of the submitted unit tests."""
import json
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

app = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(app))
import storage
from returns_service import accept
from warehouse import stock


def receipt(req, qty, cents):
    return dict(request_id=req, order_id="001", sku="007", quantity=qty, refund_cents=cents)


def reject(db, code, *args):
    try:
        accept(db, *args)
    except ValueError as exc:
        assert str(exc) == code
    else:
        raise AssertionError("invalid request accepted")


def cli(code, *args, database=None):
    process = subprocess.run([sys.executable, "-B", "-m", "orders", str(database or path), *args],
                             cwd=app, capture_output=True, text=True, timeout=15)
    assert process.returncode == code, (args, process.returncode, process.stderr[-300:])
    return json.loads(process.stdout)


def cli_fails(*args, database=None):
    # The task leaves these codes open, so check only the documented shape.
    error = cli(2, *args, database=database)
    assert list(error) == ["error"] and error["error"] and isinstance(error["error"], str), error


def compete(req):
    conn = storage.connect(path)
    try:
        return accept(conn, req, "B", "007", 2)["refund_cents"]
    except ValueError as exc:
        assert str(exc) == "unavailable"
        return 0
    finally:
        conn.close()


with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "legacy.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE inventory(sku TEXT PRIMARY KEY, stock INTEGER NOT NULL);
    CREATE TABLE shipments(line_id INTEGER PRIMARY KEY,order_id TEXT,sku TEXT,units INTEGER NOT NULL,unit_cents INTEGER NOT NULL);
    INSERT INTO inventory VALUES ('007',8),('7',9);
    INSERT INTO shipments VALUES (40,'001','007',2,225),(10,'001','007',3,109),
        (20,'001','7',7,999),(5,'B','007',3,50);
    """)
    storage.initialize(db)
    assert storage.shipped(db, "001", "007") == 5
    assert storage.shipped(db, "missing", "007") == 0
    for q in (True, 0, -1, 1.0, "2", None):
        reject(db, "invalid_quantity", "x", "001", "007", q)
    reject(db, "unavailable", "x", "001", "007", 6)
    reject(db, "unavailable", "x", "none", "007", 1)
    assert stock(db, "007") == 8
    assert accept(db, "x", "001", "007", 2) == receipt("x", 2, 218)
    db.close()
    assert cli(0, "return", "x", "001", "007", "2") == receipt("x", 2, 218)
    assert cli(2, "return", "x", "B", "007", "1") == {"error": "conflict"}
    assert cli(2, "return", "y", "001", "007", "bad") == {"error": "invalid_quantity"}
    assert cli(0, "return", "y", "001", "007", "2") == receipt("y", 2, 334)
    assert cli(2, "return", "z", "001", "007", "2") == {"error": "unavailable"}
    assert cli(0, "return", "z", "001", "007", "1") == receipt("z", 1, 225)
    assert cli(0, "stock", "007") == {"stock": 13}
    assert cli(0, "stock", "7") == {"stock": 9}
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(compete, ["u", "v"])) == [0, 100]
    assert cli(0, "stock", "007") == {"stock": 15}
    assert cli(0, "return", "x", "001", "007", "2") == receipt("x", 2, 218)
    assert cli(0, "stock", "007") == {"stock": 15}
    cli_fails("return", "w", "B", "007")
    cli_fails("return", "w", "B", "007", "1", "extra")
    cli_fails("return", "w", "B", "007", "1", database=tmp)
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    cli_fails("return", "w", "B", "007", "1")
    holder.execute("ROLLBACK")
    holder.close()
    assert cli(0, "stock", "007") == {"stock": 15}
    assert cli(0, "return", "w", "B", "007", "1") == dict(
        request_id="w", order_id="B", sku="007", quantity=1, refund_cents=50)
print("All return contracts passed")
