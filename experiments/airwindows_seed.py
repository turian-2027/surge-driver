"""Find out why Airwindows effects differ between fresh processes.

Each render is one new process. The parent runs every inner effect several times per condition and
counts how many different outputs it gets.
"""

import argparse
import collections
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PLUGIN = Path("/usr/lib/vst3/Surge XT Effects.vst3")
RATE_HZ = 48_000
SHIM = "/tmp/rand_shim.so"
CONDITIONS: dict[str, dict[str, str]] = {
    "baseline": {},
    "srand once at start": {"SEED_AT": "start"},
    "srand before each block and state load": {"SEED_AT": "always"},
    "memory filled": {"GLIBC_TUNABLES": "glibc.malloc.perturb=85"},
    "rand() constant": {"LD_PRELOAD": SHIM, "RAND_CONSTANT": "1"},
    "logged": {"LD_PRELOAD": SHIM},
}


def child(raw: float) -> None:
    import numpy as np

    from surge_driver import engine as module
    from surge_driver.wire import Setting

    seed_at = os.environ.get("SEED_AT")
    libc = ctypes.CDLL(None)
    if seed_at:
        libc.srand(1)
    engine = module.SurgeEffects(PLUGIN)
    if seed_at == "always":
        assign, silence = engine._assign, engine._play_silence

        def seeded_assign(name: str, value: object) -> None:
            libc.srand(1)
            assign(name, value)

        def seeded_silence(rate: int) -> None:
            libc.srand(1)
            silence(rate)

        engine._assign, engine._play_silence = seeded_assign, seeded_silence  # type: ignore
    # Knob 0 picks the inner effect; the next ones get the middle of their range.
    settings = (Setting(0, raw),)
    engine.load("Airwindows", settings, RATE_HZ)
    used = [s.index for s in engine.settings() if s.index and s.index % 5 == 0]
    engine.load("Airwindows", (*settings, *(Setting(i, 0.6) for i in used)), RATE_HZ)
    if seed_at == "always":
        libc.srand(1)
    noise = np.random.default_rng(0).normal(0, 0.1, (2, 2 * RATE_HZ)).astype(np.float32)
    noise[:, RATE_HZ:] = 0
    output = engine.render(noise, RATE_HZ)
    np.save(os.environ["OUT"], output)
    print("SHA", hashlib.sha256(output.tobytes()).hexdigest(), file=sys.stderr)


def render(raw: float, extra: dict[str, str], folder: Path, name: str) -> tuple[str, Path, Path]:
    out, log = folder / f"{name}.npy", folder / f"{name}.log"
    env = {**os.environ, **extra, "OUT": str(out)}
    if "LD_PRELOAD" in extra:
        env["RAND_LOG"] = str(log)
    for _ in range(6):
        log.unlink(missing_ok=True)
        done = subprocess.run(
            [sys.executable, __file__, "child", repr(raw)], env=env, capture_output=True, text=True
        )
        if done.returncode != 75:
            break
    found = [line.split()[1] for line in done.stderr.splitlines() if line.startswith("SHA ")]
    return (found[0] if found else f"FAILED {done.returncode} {done.stderr[-300:]}"), out, log


def main() -> None:
    import numpy as np

    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=5)
    repeats = parser.parse_args().repeats
    probe = subprocess.run(
        [sys.executable, "-m", "surge_driver", "probe", "--effect", "Airwindows"],
        capture_output=True, text=True, check=True,
    )
    choices: dict[str, float] = json.loads(probe.stdout)["inner_effects"]
    folder = Path(tempfile.mkdtemp())
    jobs = [(e, c, n) for e in choices for c in CONDITIONS for n in range(repeats)]

    def run(job: tuple[str, str, int]) -> tuple[str, Path, Path]:
        effect, condition, n = job
        name = f"{list(choices).index(effect)}-{list(CONDITIONS).index(condition)}-{n}"
        return render(choices[effect], CONDITIONS[condition], folder, name)

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        results = dict(zip(jobs, pool.map(run, jobs), strict=True))
    print(f"Different outputs in {repeats} fresh processes (1 means it repeats).\n")
    print("| Inner effect |", " | ".join(CONDITIONS), "| largest difference, dB re output |")
    print("| --- |" + " --- |" * (len(CONDITIONS) + 1))
    totals: collections.Counter[str] = collections.Counter()
    for effect in choices:
        cells = []
        for condition in CONDITIONS:
            shas = [results[effect, condition, n][0] for n in range(repeats)]
            bad = [s for s in shas if s.startswith("FAILED")]
            count = len(set(shas))
            totals[condition] += count > 1
            cells.append(f"error: {bad[0]}".replace("\n", " ") if bad else str(count))
        outs = [results[effect, "baseline", n][1] for n in range(repeats)]
        loud = "-"
        if all(p.exists() for p in outs):
            arrays = [np.load(p).astype(np.float64) for p in outs]
            worst = max(float(np.sqrt(np.mean((a - arrays[0]) ** 2))) for a in arrays)
            level = float(np.sqrt(np.mean(arrays[0] ** 2)))
            if worst and level:
                loud = f"{20 * np.log10(worst / level):.1f}"
        print(f"| {effect} |", " | ".join(cells), f"| {loud} |")
    print("\nEffects that vary:", dict(totals), f"of {len(choices)}\n")
    print("Calls in the logged renders, by function, thread and calling file:\n")
    callers: collections.Counter[tuple[str, ...]] = collections.Counter()
    shapes: dict[str, list[str]] = {}
    for (effect, condition, _), (_, _, log) in results.items():
        if condition != "logged" or not log.exists():
            continue
        rows = [line.split("\t") for line in log.read_text().splitlines()]
        callers.update((r[0], r[2], r[4]) for r in rows)
        seeds = [r[1] for r in rows if r[0] != "rand"]
        first = next((r[1] for r in rows if r[0] == "rand"), None)
        threads = [r[2] for r in rows if r[0] == "rand"]
        shapes.setdefault(effect, []).append(
            f"seeds={seeds} first={first} calls={len(threads)} other={threads.count('other')}"
        )
    for caller, count in callers.most_common():
        print("-", *caller, count)
    for effect, lines in shapes.items():
        print(f"\n{effect}")
        for line in lines:
            print("   ", line)


if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        child(float(sys.argv[2]))
    else:
        main()
