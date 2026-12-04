"""Lancer une phase dans un processus Windows borné et conserver son reçu."""

import argparse
import json
import os
from pathlib import Path
import subprocess
from time import perf_counter


def run_phase(folder, phase, attempt):
    root = Path.cwd().resolve()
    folder = folder.resolve(strict=True)
    if not folder.is_relative_to(root / ".runtime/v4/evaluation"):
        raise ValueError("Dossier .runtime/v4/evaluation requis")
    environment = json.loads(Path("docs/verification/v4/p0-b/environment.json").read_text(encoding="utf-8"))
    executor = environment["native"]["executable"]
    phase_module = "render" if phase == "render" else "native"
    command = [executor, "-X", "utf8", "-B", "-m", f"electromechanical_engine.v4.p0_c_bis.{phase_module}"]
    command.extend([str(folder)] if phase == "render" else [phase, str(folder)])
    prefix = f"{phase}-{attempt}"
    timeout = 90 if phase == "render" else 360
    code = None
    started = perf_counter()
    with (folder / f"{prefix}.log").open("xb") as log:
        try:
            code = subprocess.run(command, cwd=root, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                                  stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False).returncode
        finally:
            with (folder / f"{prefix}-process.json").open("x", encoding="utf-8") as out:
                json.dump({"phase": phase, "command": command, "exit_code": code,
                           "elapsed_s": perf_counter() - started, "timeout_s": timeout}, out, indent=2)
    if code != 0 or not (folder / ("views.json" if phase == "render" else f"{phase}.json")).is_file():
        raise RuntimeError(f"Phase {phase} non finalisée, code {code}. Consulter {prefix}.log.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("baseline", "build", "reopen", "extract", "render"))
    parser.add_argument("run", type=Path)
    parser.add_argument("--attempt", type=int, default=1)
    args = parser.parse_args()
    run_phase(args.run, args.phase, args.attempt)
