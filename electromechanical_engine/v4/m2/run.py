"""Supervise les processus FreeCAD de M2 et conserve chaque code de sortie."""

import argparse
import os
from pathlib import Path
import subprocess
from time import perf_counter

import psutil

from .inputs import NATIVE_BYTES, NATIVE_SECONDS, ROOT, WORKSPACE, read_json, require, sha256, write_json


def bounded(command, log, *, timeout=NATIVE_SECONDS, budget=NATIVE_BYTES):
    elapsed = perf_counter()
    peak = 0
    stopped = None
    with log.open("xb") as stream:
        with subprocess.Popen(command, cwd=WORKSPACE, stdout=stream, stderr=subprocess.STDOUT,
                              env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                              creationflags=subprocess.CREATE_NO_WINDOW) as child:
            process = psutil.Process(child.pid)
            while child.poll() is None:
                try:
                    peak = max(peak, process.memory_info().peak_wset)
                except psutil.NoSuchProcess:
                    break
                if perf_counter() - elapsed > timeout or peak > budget:
                    stopped = "time" if peak <= budget else "working_set"
                    child.kill()
                    break
                try:
                    child.wait(timeout=.25)
                except subprocess.TimeoutExpired:
                    pass
        receipt = {"command": command, "pid": process.pid, "elapsed_s": perf_counter() - elapsed,
                   "peak_working_set_bytes": peak, "timeout_s": timeout, "maximum_bytes": budget,
                   "budget_stop": stopped, "exit_code": child.returncode}
    write_json(log.with_suffix(".process.json"), receipt)
    return receipt


def native_phase(phase, run, native, expected):
    require(run.parent == ROOT and run.is_dir(), run, "dossier de travail M2 attendu")
    require(sha256(run / "protocol.json") == expected, run, "protocole différent")
    result = run / f"{phase}.json"
    require(not result.exists(), result, "reçu déjà écrit")
    receipt = bounded([str(native), "-X", "utf8", "-B", "-m", "electromechanical_engine.v4.m2.native",
                       phase, str(run), expected], run / f"{phase}.log")
    require(receipt["exit_code"] == 0 and result.is_file(), result, "phase non finalisée, consulter le journal")
    final = read_json(result)
    require(final["finalized"] and final["pid"] == receipt["pid"]
            and final["peak_working_set_bytes"] <= NATIVE_BYTES,
            result, "reçu, processus ou budget mémoire incohérent")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("build", "baseline", "reopen"))
    parser.add_argument("run", type=Path)
    parser.add_argument("protocol_sha256")
    parser.add_argument("--native", type=Path, default=Path("C:/Program Files/FreeCAD 1.1/bin/python.exe"))
    args = parser.parse_args()
    native_phase(args.phase, args.run.resolve(strict=True), args.native.resolve(strict=True), args.protocol_sha256)
