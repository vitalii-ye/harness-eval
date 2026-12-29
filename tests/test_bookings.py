import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

TASK = Path(__file__).resolve().parents[1] / "tasks/bookings"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs Node 22 or newer")
# Each entry breaks the reference solution in the way one pitfall would, and names the check that must notice.
PITFALLS = {
    "lock kept after a rejection": ("log.mjs", "  try {\n    return action();\n  } finally {\n    unlinkSync(lock);\n  }",
                                    "  const result = action();\n  unlinkSync(lock);\n  return result;", "contract"),
    "lock of another process removed": ("log.mjs", "throw new Error('busy')",
                                        "{ unlinkSync(lock); throw new Error('busy'); }", "held_lock"),
    "incomplete line rejected": ("log.mjs", "    } catch {}", "    } catch (error) { throw error; }", "interrupted"),
    "event glued to an incomplete line": ("log.mjs", "? '\\n' : ''", "? '' : ''", "interrupted"),
    "one line per booking": ("moves.mjs", "append(file, {type: 'move', request, moved});",
                             "for (const one of moved) append(file, {type: 'move', request, moved: [one]});", ""),
    "containing overlap missed": ("schedule.mjs", "a.start < b.end && b.start < a.end",
                                  "a.start >= b.start && a.start < b.end", "contract"),
    "receipt rebuilt from current state": ("moves.mjs", "return {request, moved: earlier.moved};",
                                           "return {request, moved: wanted.map(({id, to}) => "
                                           "({id, from: slot(bookings(events).get(id)), to}))};", "contract"),
    "checked before taking the lock": ("moves.mjs", "  return withLock(file, () => {\n    const events = read(file);",
                                       "  const events = read(file);\n  return withLock(file, () => {", ("processes", "waiting")),
    "partial numbers accepted": ("cli.mjs", "/^-?\\d+$/.test(text) ? Number(text) : NaN", "parseInt(text)", "contract"),
    "unformatted errors": ("cli.mjs", "error.code ?? error.message", "(() => { throw error; })()", "contract"),
}


def verify(app):
    return subprocess.run([sys.executable, "-I", "-B", str(TASK / "tests/verify.py"), str(app)],
                          timeout=60, capture_output=True, text=True)


def solved(app):
    shutil.copytree(TASK / "environment/project", app)
    for path in (TASK / "solution").glob("*.mjs"):
        shutil.copyfile(path, app / path.name)
    return app


def test_starter_fails_and_solution_passes(tmp_path):
    starter = tmp_path / "starter"
    shutil.copytree(TASK / "environment/project", starter)
    assert verify(starter).returncode != 0
    app = solved(tmp_path / "app")
    result = verify(app)
    assert result.returncode == 0, result.stderr
    for command, before in ((["node", "--test"], 0), (["node", "occupancy_probe.mjs"], 1)):
        assert subprocess.run(command, cwd=starter, capture_output=True).returncode == before
        assert subprocess.run(command, cwd=app, capture_output=True).returncode == 0


def test_verifier_catches_every_pitfall(tmp_path):
    def attempt(item):
        number, (name, (file, good, bad, check)) = item
        app = solved(tmp_path / str(number))
        source = (app / file).read_text()
        assert source.count(good) == 1, name
        (app / file).write_text(source.replace(good, bad))
        result = verify(app)
        return name, result.returncode == 1 and result.stderr.startswith(check), result.stderr

    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(attempt, enumerate(PITFALLS.items())))
    assert not [(name, error) for name, caught, error in results if not caught]


def test_prompt_leaves_the_workflow_to_the_harness():
    words = (TASK / "instruction.md").read_text().lower().replace(".", " ").split()
    assert not {"architect", "tdd", "qa", "review"} & set(words)
