"""Black-box checks independent of the submitted unit tests."""
import json
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

app = Path(sys.argv[1]).resolve()


def cli(code, *args):
    process = subprocess.run(["node", "cli.mjs", *map(str, args)], cwd=app, capture_output=True, text=True, timeout=15)
    assert process.returncode == code, (args, process.returncode, process.stdout[-300:], process.stderr[-300:])
    return json.loads(process.stdout)


def fails(*args, code=None):
    error = cli(2, *args)
    assert list(error) == ["error"] and error["error"] and isinstance(error["error"], str), (args, error)
    # Codes that the task leaves open are checked for shape only.
    assert code in (None, error["error"]), (args, error)


def script(source, *args):
    process = subprocess.run(["node", "--input-type=module", "-e", source, *map(str, args)],
                             cwd=app, capture_output=True, text=True, timeout=20)
    assert process.returncode == 0, process.stderr[-600:]
    return json.loads(process.stdout)


def slot(room, start, end):
    return dict(room=room, start=start, end=end)


def receipt(request, *moved):
    return dict(request=request, moved=[dict(id=i, **{"from": slot(*a), "to": slot(*b)}) for i, a, b in moved])


def seed(name, *rows):
    path = root / name
    path.write_text("".join(json.dumps(dict(type="book", id=i, room=r, start=s, end=e)) + "\n" for i, r, s, e in rows))
    return path


def ids(path, room):
    return [(b["id"], b["start"], b["end"]) for b in cli(0, path, "list", room)]


def contract():
    log = seed("contract.jsonl", ("a", "07", 0, 60), ("b", "07", 60, 120), ("c", "7", 0, 60), ("d", "9", 100, 110))
    swap = ("a", "07", 60, 120, "b", "07", 0, 60)
    first = receipt("r1", ("a", ("07", 0, 60), ("07", 60, 120)), ("b", ("07", 60, 120), ("07", 0, 60)))
    before = log.read_bytes()
    assert cli(0, log, "move", "r1", *swap) == first
    assert log.read_bytes().startswith(before), "existing bytes changed"
    assert ids(log, "07") == [("b", 0, 60), ("a", 60, 120)] and ids(log, "7") == [("c", 0, 60)]
    # Moving into a gap next to another booking is fine. A receipt survives later moves.
    assert cli(0, log, "move", "r2", "a", "7", 60, 90) == receipt("r2", ("a", ("07", 60, 120), ("7", 60, 90)))
    after = log.read_bytes()
    assert cli(0, log, "move", "r1", *swap) == first
    fails(log, "move", "r1", "a", "07", 60, 121, "b", "07", 0, 60, code="conflict")
    fails(log, "move", "r1", "a", "07", 60, 120, code="conflict")
    fails(log, "move", "x", "nope", "9", 0, 10, code="unknown_booking")
    fails(log, "move", "x", "a", "9", 0, 10, "a", "9", 20, 30, code="duplicate_booking")
    # An overlap that contains the other booking, and a batch whose second move fails.
    fails(log, "move", "x", "a", "9", 90, 120, code="unavailable")
    fails(log, "move", "x", "b", "8", 0, 10, "a", "9", 105, 120, code="unavailable")
    fails(log, "move", "x", "a", "8", 0, 10, "b", "8", 5, 15, code="unavailable")
    for start, end in ((10, 10), (20, 10), ("10.5", 20), ("abc", 20), (0, "20min"), ("", 20)):
        fails(log, "move", "x", "a", "8", start, end, code="invalid_time")
    assert log.read_bytes() == after, "a rejected or repeated request wrote to the log"
    assert not Path(str(log) + ".lock").exists(), "lock left behind"
    assert cli(0, log, "move", "x", "a", "8", 0, 10)["request"] == "x"
    fails(log, "book", "e", "9", 90, 120, code="unavailable")
    assert cli(0, log, "book", "e", "9", 110, 120) == dict(id="e", **slot("9", 110, 120))


def api():
    log = seed("api.jsonl", ("a", "1", 0, 10))
    result = script("""
const {move} = await import(process.cwd() + '/moves.mjs');
const file = process.argv[1], out = [];
for (const [start, end] of [['0', 5], [1.5, 5], [NaN, 5], [5, 5], [0, undefined]]) {
  try { move(file, 'x', [{id: 'a', room: '2', start, end}]); out.push('accepted'); }
  catch (error) { out.push(error.message); }
}
console.log(JSON.stringify([out, move(file, 'x', [{id: 'a', room: '2', start: 0, end: 5}])]));
""", log)
    assert result == [["invalid_time"] * 5, receipt("x", ("a", ("1", 0, 10), ("2", 0, 5)))], result


def bad_commands():
    log = seed("bad.jsonl", ("a", "1", 0, 10))
    for args in ((), (log,), (log, "unknown"), (log, "list"), (log, "move"), (log, "move", "r"),
                 (log, "move", "r", "a", "2", 0), (log, "move", "r", "a", "2", 0, 5, "b")):
        fails(*args)
    folder = root / "folder"
    folder.mkdir()
    fails(folder, "list", "1")
    fails(folder, "move", "r", "a", "2", 0, 5)
    assert ids(log, "1") == [("a", 0, 10)]
    assert cli(0, root / "missing.jsonl", "list", "1") == []


def interrupted_writes():
    rows = [("a", "1", 0, 10), ("b", "2", 0, 10)]
    log = seed("torn.jsonl", *rows)
    with log.open("ab") as stream:
        stream.write(b'{"type":"book","id":"lost","room":"1","sta')
    before = log.read_bytes()
    assert ids(log, "1") == [("a", 0, 10)]
    cli(0, log, "move", "r1", "a", "3", 0, 10)
    cli(0, log, "book", "c", "1", 0, 10)
    assert log.read_bytes().startswith(before), "existing bytes changed"
    assert (ids(log, "1"), ids(log, "3")) == ([("c", 0, 10)], [("a", 0, 10)])
    # Cut a two-booking move at every byte. Readers must see both moves or neither.
    whole = seed("whole.jsonl", *rows)
    kept = len(whole.read_bytes())
    cli(0, whole, "move", "r", "a", "2", 0, 10, "b", "1", 0, 10)
    states = script("""
import {readFileSync, writeFileSync} from 'node:fs';
const {list} = await import(process.cwd() + '/schedule.mjs');
const [file, kept] = process.argv.slice(1), data = readFileSync(file), seen = [];
for (let size = Number(kept); size <= data.length; size++) {
  writeFileSync(file + '.cut', data.subarray(0, size));
  seen.push(['1', '2'].map(room => list(file + '.cut', room).map(b => b.id).join()).join('|'));
}
console.log(JSON.stringify([seen[0], seen.at(-1), [...new Set(seen)]]));
""", whole, kept)
    assert states == ["a|b", "b|a", ["a|b", "b|a"]], states


def processes():
    names = [f"p{i}" for i in range(6)]
    log = seed("race.jsonl", *((n, n, 0, 10) for n in names), ("z", "z", 0, 10))

    def run(*args):
        process = subprocess.run(["node", "cli.mjs", str(log), "move", *map(str, args)], cwd=app,
                                 capture_output=True, text=True, timeout=15)
        return process.returncode, json.loads(process.stdout)

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda n: run("q-" + n, n, "hall", 0, 10), names))
        assert sorted(code for code, _ in results) == [0, 2, 2, 2, 2, 2], results
        assert all(body == {"error": "unavailable"} for code, body in results if code), results
        same = list(pool.map(lambda _: run("same", "z", "y", 0, 10), range(4)))
    assert same == [(0, receipt("same", ("z", ("z", 0, 10), ("y", 0, 10))))] * 4, same
    assert len(ids(log, "hall")) == 1


def waiting():
    # Another tool books the slot while a move waits for the lock.
    log = seed("waiting.jsonl", ("a", "1", 0, 10))
    lock = Path(str(log) + ".lock")
    lock.touch()
    process = subprocess.Popen(["node", "cli.mjs", str(log), "move", "r", "a", "2", "0", "10"], cwd=app,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1)
    with log.open("a") as stream:
        stream.write(json.dumps(dict(type="book", id="b", **slot("2", 5, 15))) + "\n")
    lock.unlink()
    out, _ = process.communicate(timeout=15)
    assert (process.returncode, json.loads(out)) == (2, {"error": "unavailable"}), out
    assert (ids(log, "1"), ids(log, "2")) == ([("a", 0, 10)], [("b", 5, 15)])


def held_lock():
    log = seed("held.jsonl", ("a", "1", 0, 10))
    lock = Path(str(log) + ".lock")
    lock.touch()
    fails(log, "move", "r", "a", "2", 0, 10)
    assert lock.exists(), "removed a lock that another process holds"
    lock.unlink()
    assert cli(0, log, "move", "r", "a", "2", 0, 10)["request"] == "r"


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for check in (contract, api, bad_commands, interrupted_writes, processes, waiting, held_lock):
        try:
            check()
        except Exception as exc:
            print(f"{check.__name__}: {type(exc).__name__}: {exc}", file=sys.stderr)
            raise SystemExit(1)
print("All booking contracts passed")
