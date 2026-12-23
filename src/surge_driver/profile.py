"""Time the plug-in's main steps and measure memory growth. Linux only."""

import json
import platform
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from importlib.metadata import version
from pathlib import Path

import numpy as np

from surge_driver.loading import STUCK_EXIT_CODE
from surge_driver.renderer import InProcessRenderer

_REPEATS = 20
_MEMORY_RENDERS = 200
_RATE_HZ = 48_000
_EFFECT = "Reverb 2"


@dataclass(frozen=True, slots=True)
class Timing:
    """Milliseconds for one step."""

    step: str
    median_ms: float
    min_ms: float
    max_ms: float
    count: int


def _time(step: str, action: Callable[[], object]) -> Timing:
    samples = []
    for _ in range(_REPEATS):
        start = time.perf_counter()
        action()
        samples.append(1000 * (time.perf_counter() - start))
    return Timing(step, statistics.median(samples), min(samples), max(samples), len(samples))


def _start_process(plugin_path: Path) -> None:
    """Return at the first byte of output, which comes once the plug-in is loaded."""
    command = [sys.executable, "-m", "surge_driver", "--plugin", str(plugin_path), "probe"]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        if process.stdout is None or not process.stdout.read(1):
            if process.wait() == STUCK_EXIT_CODE:
                raise SystemExit(STUCK_EXIT_CODE)
            raise RuntimeError("the probe process printed nothing")
        process.kill()


def _proc_value(path: str, key: str) -> str:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return next(line.partition(":")[2].strip() for line in lines if line.startswith(key))


def _resident_mb() -> float:
    return int(_proc_value("/proc/self/status", "VmRSS").split()[0]) / 1024


def run_profile(plugin_path: Path) -> str:
    """Run every measurement and return a Markdown table followed by JSON."""
    fresh = InProcessRenderer(plugin_path, reuse_instance=False)
    second = np.random.default_rng(0).uniform(-0.25, 0.25, (2, _RATE_HZ)).astype(np.float32)
    timings = [
        _time("process start to plug-in loaded", lambda: _start_process(plugin_path)),
        _time("new instance, old one freed", fresh.engine),
    ]
    engine = InProcessRenderer(plugin_path, reuse_instance=True).engine()

    def load() -> None:
        engine.load(_EFFECT, (), _RATE_HZ)

    load()
    timings += [
        _time("reset alone", engine.reset),
        _time("load the effect again with its settings", load),
        _time("render 1 s of stereo at 48 kHz", lambda: engine.render(second, _RATE_HZ)),
    ]
    before = _resident_mb()
    for _ in range(_MEMORY_RENDERS):
        instance = fresh.engine()
        instance.load(_EFFECT, (), _RATE_HZ)
        instance.render(second, _RATE_HZ)
        del instance  # so that the next call can free it
    after = _resident_mb()
    result = {
        "effect": _EFFECT,
        "cpu": _proc_value("/proc/cpuinfo", "model name"),
        "os": platform.freedesktop_os_release()["PRETTY_NAME"],
        "kernel": platform.release(),
        "python": platform.python_version(),
        "pedalboard": version("pedalboard"),
        "plugin": engine.plugin_version,
        "timings": [asdict(timing) for timing in timings],
        "memory_mb": {"renders": _MEMORY_RENDERS, "before": before, "after": after},
    }
    rows = [
        f"| {t.step} | {t.median_ms:.1f} | {t.min_ms:.1f} to {t.max_ms:.1f} | {t.count} |"
        for t in timings
    ]
    table = ["| Step | Median (ms) | Range (ms) | Count |", "| --- | --- | --- | --- |", *rows]
    memory = (
        f"Memory in use: {before:.0f} MB before and {after:.0f} MB after "
        f"{_MEMORY_RENDERS} renders with fresh instances."
    )
    return "\n".join([*table, "", memory, "", "```json", json.dumps(result, indent=2), "```"])
