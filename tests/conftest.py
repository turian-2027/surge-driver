"""Shared helpers: synthetic sounds, driver calls and result files."""

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from surge_driver.audio import Audio, write_stereo
from surge_driver.wire import Rendered, Reply, parse_reply

RATE_HZ = 48_000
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
    paths = {"input_path": str(source), "output_path": str(output)}
    return json.dumps({**paths, "effect": effect, "settings": settings, **more})


def serve(lines: list[str], isolation: str = "fresh-process") -> list[Reply]:
    """Send request lines to one `serve` process and return its replies."""
    command = [sys.executable, "-m", "surge_driver", "serve", "--isolation", isolation]
    done = subprocess.run(
        command, input="\n".join(lines) + "\n", stdout=subprocess.PIPE, text=True, timeout=600
    )
    assert done.returncode == 0, f"serve exited with {done.returncode}"
    return [parse_reply(line) for line in done.stdout.splitlines()]


def render(line: str) -> Rendered:
    """Render one request in a fresh process."""
    (reply,) = serve([line])
    assert isinstance(reply, Rendered), reply
    return reply


def read_output(path: Path) -> Audio:
    """Read back the driver's own fixed WAV layout."""
    return np.frombuffer(path.read_bytes()[58:], "<f4").reshape(-1, 2).T


def level_db(signal: Audio, reference: Audio) -> float:
    """RMS level of one signal relative to another. Silence reads as about -280 dB."""
    power = np.mean(np.square(signal, dtype=np.float64)) + 1e-30
    return float(10 * np.log10(power / np.mean(np.square(reference, dtype=np.float64))))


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
