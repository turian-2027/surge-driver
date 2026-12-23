"""Time the plug-in's main steps and whole requests, and measure memory growth. Linux only."""

import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path

import numpy as np

from surge_driver.loading import STUCK_EXIT_CODE
from surge_driver.renderer import InProcessRenderer
from surge_driver.requests_profile import (
    BATCH_SECONDS,
    RATE_HZ,
    Row,
    ffmpeg_version,
    milliseconds,
    profile_batches,
    profile_requests,
    profile_stages,
)

_MEMORY_RENDERS = 50
_EFFECT_REPEATS = 5
_EFFECT = "Reverb 2"


def _samples(action: Callable[[], object], repeats: int) -> list[float]:
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        action()
        samples.append(time.perf_counter() - start)
    return samples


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


def _profile_steps(plugin_path: Path, repeats: int) -> list[Row]:
    fresh = InProcessRenderer(plugin_path, reuse_instance=False)
    engine = InProcessRenderer(plugin_path, reuse_instance=True).engine()

    def load() -> None:
        engine.load(_EFFECT, (), RATE_HZ)

    load()
    steps: dict[str, Callable[[], object]] = {
        "process start to plug-in loaded": lambda: _start_process(plugin_path),
        "new instance, old one freed": fresh.engine,
        "reset alone": engine.reset,
        "load the effect again with its settings": load,
    }
    return [{"Step": step, **milliseconds(_samples(do, repeats))} for step, do in steps.items()]


def _profile_memory(plugin_path: Path) -> Row:
    fresh = InProcessRenderer(plugin_path, reuse_instance=False)
    second = np.random.default_rng(0).uniform(-0.25, 0.25, (2, RATE_HZ)).astype(np.float32)
    before = _resident_mb()
    for _ in range(_MEMORY_RENDERS):
        instance = fresh.engine()
        instance.load(_EFFECT, (), RATE_HZ)
        instance.render(second, RATE_HZ)
        del instance  # so that the next call can free it
    after = _resident_mb()
    return {"Renders": _MEMORY_RENDERS, "Before (MB)": round(before), "After (MB)": round(after)}


def _profile_effects(plugin_path: Path) -> tuple[list[Row], str]:
    """Time the rendering alone for every effect, slowest first."""
    engine = InProcessRenderer(plugin_path, reuse_instance=True).engine()
    frames = round(BATCH_SECONDS * RATE_HZ)
    sound = np.random.default_rng(0).uniform(-0.25, 0.25, (2, frames)).astype(np.float32)
    rows: list[Row] = []
    for effect in engine.effect_names:
        engine.load(effect, (), RATE_HZ)
        samples = _samples(lambda: engine.render(sound, RATE_HZ), _EFFECT_REPEATS)
        rows.append({"Effect": effect, **milliseconds(samples)})
    rows.sort(key=lambda row: float(row["Median (ms)"]), reverse=True)
    return rows, engine.plugin_version


def _table(title: str, rows: list[Row]) -> str:
    lines = [f"### {title}", "", f"| {' | '.join(rows[0])} |", "| --- " * len(rows[0]) + "|"]
    lines += [f"| {' | '.join(str(value) for value in row.values())} |" for row in rows]
    return "\n".join(lines) + "\n"


def run_profile(plugin_path: Path, repeats: int) -> str:
    """Run every measurement and return Markdown tables followed by JSON."""
    started = time.perf_counter()
    # A stuck load in this process ends the whole profile, so these short parts come first.
    steps = _profile_steps(plugin_path, repeats)
    memory = _profile_memory(plugin_path)
    effects, plugin_version = _profile_effects(plugin_path)
    stages = profile_stages(plugin_path, repeats)
    requests, costs = profile_requests(plugin_path, repeats)
    batches = profile_batches(plugin_path)
    machine: Row = {
        "cpu": _proc_value("/proc/cpuinfo", "model name"),
        "cores": os.process_cpu_count() or 1,
        "os": platform.freedesktop_os_release()["PRETTY_NAME"],
        "kernel": platform.release(),
        "python": platform.python_version(),
        "pedalboard": version("pedalboard"),
        "plugin": plugin_version,
        "ffmpeg": ffmpeg_version() or "not installed",
        "profile_seconds": round(time.perf_counter() - started, 1),
    }
    tables = {
        "Whole requests, from sending the line to the reply with the file written": requests,
        "Whole requests, split into fixed cost and cost per second of audio": costs,
        f"Rendering alone, {BATCH_SECONDS:g} s of audio, each effect at its defaults": effects,
        f"Batches of {BATCH_SECONDS:g} s requests (each stuck load costs about 5 s)": batches,
        f"Where a fresh process spends its time, {BATCH_SECONDS:g} s through Chorus": stages,
        f"Steps, using {_EFFECT}": steps,
        f"Memory, one new instance per render, using {_EFFECT}": [memory],
        "Machine": [{"What": what, "Value": value} for what, value in machine.items()],
    }
    text = "\n".join(_table(title, rows) for title, rows in tables.items())
    result = json.dumps({"machine": machine, "tables": tables}, indent=2)
    return f"{text}\n```json\n{result}\n```"
