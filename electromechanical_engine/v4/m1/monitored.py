"""Conserver la télémétrie M1 même si le solveur refuse un cycle avant publication."""

from contextlib import redirect_stdout
from pathlib import Path
import sys
from time import perf_counter

from ..m0.inputs import require
from ..m0.run import write_json
from ..p0_b.geometry_smoke import peak_working_set_bytes
from . import authority, run


def observations(lines):
    profiles = []
    for line in lines:
        if line.startswith("A* "):
            _, cycle, index, stop, _, expansions, _, seconds, _, peak = line.split()
            profiles.append({"cycle": int(cycle), "profile": int(index), "stop": stop,
                             "expansions": int(expansions), "seconds": float(seconds),
                             "peak_working_set_bytes": int(peak)})
    return profiles


def measure(operation, folder):
    log = folder / "search.log"
    started = perf_counter()
    error = None
    with log.open("x", encoding="utf-8") as stream:
        try:
            with redirect_stdout(stream):
                operation()
        except BaseException as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            elapsed = perf_counter() - started
            peak = peak_working_set_bytes()
            stream.flush()
            profiles = observations(log.read_text(encoding="utf-8").splitlines())
            write_json(folder / "telemetry.json", {
                "error": error, "elapsed_s": elapsed, "peak_working_set_bytes": peak,
                "profiles": profiles, "completed_profile_expansions": sum(p["expansions"] for p in profiles)})


if __name__ == "__main__":
    folder = Path(sys.argv[1]).absolute()
    root = authority.RUNTIME / "cap01"
    require(folder.resolve() == folder and folder.is_relative_to(root) and folder != root,
            folder, "nouveau répertoire CAP-01 attendu")
    folder.mkdir(parents=True)
    sys.argv[1] = str(folder / "search")
    measure(run.main, folder)
