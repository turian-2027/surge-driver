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
    "srand ignored": {"LD_PRELOAD": "/tmp/no_srand.so"},
    "all seeds fixed": {"LD_PRELOAD": "/tmp/fixed_seeds.so"},
}
OTHERS = ("Tape", "Spring Reverb", "Combulator", "Flanger", "Phaser", "Floaty Delay", "Treemonster",
          "Neuron", "Nimbus")


def child(effect: str, raw: float) -> None:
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
    chosen = (Setting(0, raw),) if effect == "Airwindows" else ()
    engine.load(effect, chosen, RATE_HZ)
    knobs = [s.index for s in engine.settings() if s.index % 5 == 0 and (s.index or not chosen)]
    # Two positions of every knob, played one after the other in the parent's two jobs.
    value = float(os.environ["KNOBS"])
    engine.load(effect, (*chosen, *(Setting(i, value) for i in knobs)), RATE_HZ)
    if seed_at == "always":
        libc.srand(1)
    noise = np.random.default_rng(0).normal(0, 0.1, (2, 2 * RATE_HZ)).astype(np.float32)
    noise[:, RATE_HZ:] = 0
    output = engine.render(noise, RATE_HZ)
    np.save(os.environ["OUT"], output)
    print("SHA", hashlib.sha256(output.tobytes()).hexdigest(), file=sys.stderr)


def render(effect: str, raw: float, knobs: str, extra: dict[str, str], folder: Path, name: str) -> tuple[str, Path, Path]:
    out, log = folder / f"{name}.npy", folder / f"{name}.log"
    env = {**os.environ, **extra, "OUT": str(out), "KNOBS": knobs}
    if "LD_PRELOAD" in extra:
        env["RAND_LOG"] = str(log)
    for _ in range(6):
        log.unlink(missing_ok=True)
        done = subprocess.run(
            [sys.executable, __file__, "child", effect, repr(raw)], env=env, capture_output=True, text=True
        )
        if done.returncode != 75:
            break
    found = [line.split()[1] for line in done.stderr.splitlines() if line.startswith("SHA ")]
    return (found[0] if found else f"FAILED {done.returncode} {done.stderr[-300:]}"), out, log


def main() -> None:
    import numpy as np

    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--shards", type=int, default=1)
    arguments = parser.parse_args()
    repeats = arguments.repeats
    probe = subprocess.run(
        [sys.executable, "-m", "surge_driver", "probe", "--effect", "Airwindows"],
        capture_output=True, text=True, check=True,
    )
    inner = json.loads(probe.stdout)["inner_effects"]
    sources = [("Airwindows", name, raw) for name, raw in inner.items()]
    sources += [(name, name, 0.0) for name in OTHERS]
    cases = [(f"{n} at {k}", (e, r, k)) for e, n, r in sources for k in ("0.35", "0.7")]
    choices = dict(cases[arguments.shard :: arguments.shards])
    folder = Path(tempfile.mkdtemp())
    jobs = [(e, c, n) for e in choices for c in CONDITIONS for n in range(repeats)]

    def run(job: tuple[str, str, int]) -> tuple[str, Path, Path]:
        effect, condition, n = job
        name = f"{list(choices).index(effect)}-{list(CONDITIONS).index(condition)}-{n}"
        return render(*choices[effect], CONDITIONS[condition], folder, name)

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


if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        child(sys.argv[2], float(sys.argv[3]))
    else:
        main()
