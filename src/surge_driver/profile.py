"""Time whole requests, batches and every effect, and measure memory growth. Linux only."""

import json
import os
import platform
import time
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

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
from surge_driver.wire import Setting

if TYPE_CHECKING:
    from surge_driver.engine import SurgeEffects

_MEMORY_RENDERS = 50
_EFFECT_REPEATS = 5
_EFFECT = "Reverb 2"
_AUDIBLE = 0.001


def _samples(action: Callable[[], object], repeats: int) -> list[float]:
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        action()
        samples.append(time.perf_counter() - start)
    return samples


def _proc_value(path: str, key: str) -> str:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return next(line.partition(":")[2].strip() for line in lines if line.startswith(key))


def _resident_mb() -> float:
    return int(_proc_value("/proc/self/status", "VmRSS").split()[0]) / 1024


def _profile_memory(plugin_path: Path) -> Row:
    fresh = InProcessRenderer(plugin_path, reuse_instance=False)
    second = np.random.default_rng(0).uniform(-0.25, 0.25, (2, RATE_HZ)).astype(np.float32)

    def render_once() -> None:
        instance = fresh.engine()
        instance.load(_EFFECT, (), RATE_HZ)
        instance.render(second, RATE_HZ)

    render_once()  # the first one also loads the libraries, which is not growth
    before = _resident_mb()
    for _ in range(_MEMORY_RENDERS):
        render_once()
    after = _resident_mb()
    return {"Renders": _MEMORY_RENDERS, "Before (MB)": round(before), "After (MB)": round(after)}


def _profile_effects(plugin_path: Path) -> tuple[list[Row], str]:
    """Time the rendering alone for every effect that makes a sound, slowest first."""
    engine = InProcessRenderer(plugin_path, reuse_instance=True).engine()
    frames = round(BATCH_SECONDS * RATE_HZ)
    sound = np.random.default_rng(0).uniform(-0.25, 0.25, (2, frames)).astype(np.float32)
    rows: list[Row] = []
    for effect in engine.effect_names:
        if effect == "Vocoder":  # silent without the side chain
            continue
        engine.load(effect, (), RATE_HZ)
        label = effect
        if effect == "Nimbus":  # at its defaults it makes no grains
            label = "Nimbus, Size and Density at 0.7, Mix at 100%"
            raw = {"Size": 0.7, "Density": 0.7, "Mix": 1.0}
            engine.load(effect, _settings_by_name(engine, raw), RATE_HZ)
        if np.abs(engine.render(sound, RATE_HZ)[:, frames // 2 :]).max() < _AUDIBLE:
            raise RuntimeError(f"{label} is silent, so its time means little")
        samples = _samples(lambda: engine.render(sound, RATE_HZ), _EFFECT_REPEATS)
        rows.append({"Effect": label, **milliseconds(samples)})
    rows.sort(key=lambda row: float(row["Median (ms)"]), reverse=True)
    return rows, engine.plugin_version


def _settings_by_name(engine: "SurgeEffects", raw: dict[str, float]) -> tuple[Setting, ...]:
    knobs = [setting for setting in engine.settings() if setting.index % 5 == 0]
    return tuple(
        Setting(knob.index, value)
        for knob in knobs
        for ending, value in raw.items()
        if knob.name.endswith(ending)
    )


def _table(title: str, note: str, rows: list[Row]) -> str:
    lines = [f"### {title}", "", note, "", f"| {' | '.join(rows[0])} |"]
    lines += ["| --- " * len(rows[0]) + "|"]
    lines += [f"| {' | '.join(str(value) for value in row.values())} |" for row in rows]
    return "\n".join(lines) + "\n"


def run_profile(plugin_path: Path, repeats: int) -> str:
    """Run every measurement and return Markdown tables followed by JSON."""
    started = time.perf_counter()
    # A stuck load in this process ends the whole profile, so these short parts come first.
    memory = _profile_memory(plugin_path)
    effects, plugin_version = _profile_effects(plugin_path)
    stages, stuck = profile_stages(plugin_path, repeats)
    requests = profile_requests(plugin_path, repeats)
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
    waited = "Stuck loads are counted in the last column, and their wait of about 5 s is included."
    none = "Stuck loads: 0. One here would have ended the profile with exit code 75."
    ffmpeg = (
        "ffmpeg runs one thread per worker. Its chorus has one voice and Surge's has four, "
        "so ffmpeg shows a cost for scale, not equal work."
    )
    length = f"{BATCH_SECONDS:g} s"
    tables = [
        (
            "Whole requests, from sending the line to the reply with the file written",
            f"{waited} {ffmpeg}",
            requests,
        ),
        (f"Batches of {length} requests", f"{waited} {ffmpeg}", batches),
        (f"Rendering alone, {length} of audio, effects at their defaults", none, effects),
        (
            f"Where a fresh process spends its time, {length} through Chorus",
            f"Stuck loads: {stuck}. They were started again, and are not in these times.",
            stages,
        ),
        (f"Memory, one new instance per render, using {_EFFECT}", none, [memory]),
        ("Machine", "", [{"What": what, "Value": value} for what, value in machine.items()]),
    ]
    text = "\n".join(_table(*table) for table in tables)
    results = [{"title": title, "note": note, "rows": rows} for title, note, rows in tables]
    return f"{text}\n```json\n{json.dumps(results, indent=2)}\n```"
