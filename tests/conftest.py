"""Shared helpers: synthetic sounds, driver calls and result files."""

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pytest

from surge_driver.audio import Audio, write_stereo
from surge_driver.loading import STUCK_EXIT_CODE
from surge_driver.wire import Rendered, Reply, parse_reply

RATE_HZ = 48_000
SERVE_SECONDS = 20
# Clearly compressing: a low threshold and a high ratio. Logical also raises quiet sound here.
COMPRESSORS = {
    "Logical": {"Threshold": 0.0, "Ratio": 1.0, "Attack": 0.2, "Makeup Gain": 0.5, "Mix": 1.0},
    "Pressure": {"Amount": 0.8, "Reaction Speed": 0.5, "Mewiness": 1.0, "Output": 0.25},
}
RESULTS = Path(__file__).parent.parent / "results"


def synthetic_sound(frames: int = RATE_HZ) -> Audio:
    """Return a rising tone plus seeded noise, different in each channel."""
    time = np.arange(frames) / RATE_HZ
    tone = 0.2 * np.sin(2 * np.pi * (100 * time + 2000 * time**2))
    noise = np.random.default_rng(1).uniform(-0.05, 0.05, (2, frames))
    sound: Audio = (np.stack([tone, tone[::-1]]) + noise).astype(np.float32)
    return sound


def request_line(source: Path, output: Path, effect: str, **more: Any) -> str:  # noqa: ANN401
    """Build one request line."""
    settings = [{"index": index, "raw": raw} for index, raw in more.pop("settings", {}).items()]
    settings += [{"index": index, "whole": n} for index, n in more.pop("whole", {}).items()]
    paths = {"input_path": str(source), "output_path": str(output)}
    return json.dumps({**paths, "effect": effect, "settings": settings, **more})


class Run(NamedTuple):
    """How one `serve` process ended, and what it replied."""

    status: str
    replies: list[Reply]
    stuck_loads: int


def try_serve(lines: list[str], isolation: str) -> Run:
    """Send request lines to one `serve` process, and stop it if it takes too long.

    If the plug-in gets stuck while loading, start again and count it.
    """
    command = [sys.executable, "-m", "surge_driver", "serve", "--isolation", isolation]
    for stuck_loads in range(4):
        with subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as process:
            try:
                output, _ = process.communicate("\n".join(lines) + "\n", SERVE_SECONDS)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                return Run("hangs", [], stuck_loads)
        if process.returncode != STUCK_EXIT_CODE:
            break
    replies = [parse_reply(line) for line in output.splitlines()]
    status = "ok" if process.returncode == 0 else f"exits with {process.returncode}"
    return Run(status, replies, stuck_loads)


def probe(*arguments: str) -> dict[str, Any]:
    """Run `probe`, and start again if the plug-in gets stuck while loading."""
    command = [sys.executable, "-m", "surge_driver", "probe", *arguments]
    for _ in range(4):
        done = subprocess.run(command, stdout=subprocess.PIPE, timeout=20, check=False)
        if done.returncode != STUCK_EXIT_CODE:
            break
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def airwindows_settings(inner_effect: str, knobs: dict[str, float]) -> dict[int, float]:
    """Look up an Airwindows inner effect and its knobs by name, the way a caller would."""
    choice = probe("--effect", "Airwindows")["inner_effects"][inner_effect]
    shown = probe("--effect", "Airwindows", "--set", f"0={choice}")["settings"]
    assert shown[0]["text"] == inner_effect
    settings = {0: choice}
    for name, raw in knobs.items():
        (index,) = [s["index"] for s in shown if s["index"] % 5 == 0 and s["name"].endswith(name)]
        settings[index] = raw
    assert len(settings) == sum(s["index"] % 5 == 0 for s in shown), "every knob must be set"
    return settings


def serve(lines: list[str], isolation: str = "fresh-process") -> list[Reply]:
    """Send request lines to one `serve` process that must end well, and return its replies."""
    run = try_serve(lines, isolation)
    assert run.status == "ok", run
    return run.replies


def render(line: str) -> Rendered:
    """Render one request in a fresh process."""
    (reply,) = serve([line])
    assert isinstance(reply, Rendered), reply
    return reply


def render_all(lines: list[str]) -> list[Rendered]:
    """Render every request in its own fresh process."""
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(render, lines))


def read_output(path: Path) -> Audio:
    """Read back the driver's own fixed WAV layout."""
    return np.frombuffer(path.read_bytes()[58:], "<f4").reshape(-1, 2).T


def level_db(sound: Audio, reference: Audio) -> float:
    """RMS level of one signal relative to another. Silence reads as about -280 dB."""
    power, reference_power = (
        np.mean(np.square(audio, dtype=np.float64)) + 1e-30 for audio in (sound, reference)
    )
    return float(10 * np.log10(power / reference_power))


def report(name: str, title: str, rows: list[dict[str, Any]]) -> None:
    """Save a result as a Markdown table and as JSON."""
    RESULTS.mkdir(exist_ok=True)
    table = [f"### {title}", "", "| " + " | ".join(rows[0]) + " |", "| --- " * len(rows[0]) + "|"]
    table += ["| " + " | ".join(str(value) for value in row.values()) + " |" for row in rows]
    (RESULTS / f"{name}.md").write_text("\n".join(table) + "\n\n", encoding="utf-8")
    (RESULTS / f"{name}.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


@pytest.fixture(scope="session")
def make_input(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str, Audio], Path]:
    """Write a stereo input file."""
    folder = tmp_path_factory.mktemp("inputs")

    def make(name: str, audio: Audio) -> Path:
        path = folder / f"{name}.wav"
        write_stereo(path, audio, RATE_HZ)
        return path

    return make
