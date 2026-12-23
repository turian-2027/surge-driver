"""Time whole requests as a caller sees them, with plain ffmpeg for scale."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Protocol

import numpy as np

from surge_driver.audio import write_stereo
from surge_driver.loading import STUCK_EXIT_CODE
from surge_driver.renderer import Isolation
from surge_driver.wire import parse_reply

Row = dict[str, str | int | float]

RATE_HZ = 48_000
LENGTHS_SECONDS = (0.75, 1.5, 3.0, 12.0)
BATCH_SECONDS = 3.0
_BATCH_REQUESTS = 24
_BATCH_REQUESTS_PER_WORKER = 12
_SETTINGS = {"EQ": [{"index": 0, "raw": 0.5625}], "Chorus": []}
_FFMPEG_FILTERS = {
    "EQ": "equalizer=f=1000:t=o:w=1:g=6",
    "Chorus": "chorus=0.7:0.9:55:0.4:0.25:2",
}


def milliseconds(samples: list[float]) -> Row:
    """Summarize samples given in seconds."""
    median, high = (float(value) for value in np.percentile(samples, (50, 95)) * 1000)
    return {
        "Median (ms)": round(median, 1),
        "95th percentile (ms)": round(high, 1),
        "Count": len(samples),
    }


class Caller(Protocol):
    """Something that turns an input file into an output file."""

    stuck_loads: int

    def ask(self, effect: str, source: Path, output: Path) -> None:
        """Return once the output file is written."""

    def close(self) -> None:
        """Stop any process that is still running."""


class ServeCaller:
    """Talks to one `serve` process, and starts it again if the plug-in gets stuck."""

    def __init__(self, plugin_path: Path, isolation: Isolation) -> None:
        program = [sys.executable, "-m", "surge_driver", "--plugin", str(plugin_path)]
        self._command = [*program, "serve", "--isolation", isolation]
        self.stuck_loads = 0
        self._process = self._start()

    def _start(self) -> subprocess.Popen[str]:
        pipe = subprocess.PIPE
        return subprocess.Popen(self._command, stdin=pipe, stdout=pipe, text=True)

    def ask(self, effect: str, source: Path, output: Path) -> None:
        """Send one request line and wait for its reply."""
        paths = {"input_path": str(source), "output_path": str(output)}
        line = json.dumps({**paths, "effect": effect, "settings": _SETTINGS[effect]})
        while not (answer := self._exchange(line)):
            if self._process.wait() != STUCK_EXIT_CODE:
                raise RuntimeError(f"serve exited with code {self._process.returncode}")
            self.stuck_loads += 1
            self._process = self._start()
        reply = parse_reply(answer)
        if not reply.ok:
            raise RuntimeError(reply.error)
        self.stuck_loads += reply.load_attempts - 1

    def _exchange(self, line: str) -> str:
        if self._process.stdin is None or self._process.stdout is None:
            raise RuntimeError("serve has no pipes")
        self._process.stdin.write(line + "\n")
        self._process.stdin.flush()
        return self._process.stdout.readline()

    def close(self) -> None:
        """End the input, which ends `serve`."""
        self._process.communicate()


class FfmpegCaller:
    """Starts ffmpeg once per request."""

    stuck_loads = 0

    def ask(self, effect: str, source: Path, output: Path) -> None:
        """Run one filter and write a float32 WAV file, as this driver does."""
        quiet = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
        filters = ["-i", str(source), "-af", _FFMPEG_FILTERS[effect], "-c:a", "pcm_f32le"]
        subprocess.run([*quiet, *filters, str(output)], check=True)

    def close(self) -> None:
        """Nothing keeps running."""


def ffmpeg_version() -> str | None:
    """Return the first line of `ffmpeg -version`, or None without ffmpeg."""
    if shutil.which("ffmpeg") is None:
        return None
    shown = subprocess.run(["ffmpeg", "-version"], stdout=subprocess.PIPE, text=True, check=True)
    return shown.stdout.splitlines()[0]


def _serve_caller(plugin_path: Path, isolation: Isolation) -> Callable[[], Caller]:
    return lambda: ServeCaller(plugin_path, isolation)


def _callers(plugin_path: Path) -> dict[str, Callable[[], Caller]]:
    callers = {str(mode): _serve_caller(plugin_path, mode) for mode in Isolation}
    if ffmpeg_version() is not None:
        callers["ffmpeg"] = FfmpegCaller
    return callers


def write_noise(path: Path, seconds: float) -> None:
    """Write stereo noise as an input file."""
    frames = round(seconds * RATE_HZ)
    noise = np.random.default_rng(0).uniform(-0.25, 0.25, (2, frames)).astype(np.float32)
    write_stereo(path, noise, RATE_HZ)


def profile_requests(plugin_path: Path, repeats: int) -> tuple[list[Row], list[Row]]:
    """Time single requests at each length, then split them into fixed and per-second cost."""
    rows: list[Row] = []
    costs: list[Row] = []
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        sources = {seconds: folder / f"{seconds}.wav" for seconds in LENGTHS_SECONDS}
        for seconds, source in sources.items():
            write_noise(source, seconds)
        for label, make in _callers(plugin_path).items():
            with closing(make()) as caller:
                for effect in _SETTINGS:
                    caller.ask(effect, sources[LENGTHS_SECONDS[0]], folder / "out.wav")
                    medians = []
                    for seconds, source in sources.items():
                        row = _time_requests(caller, effect, source, folder / "out.wav", repeats)
                        medians.append(float(row["Median (ms)"]))
                        rows.append(
                            {"Caller": label, "Effect": effect, "Input (s)": seconds, **row}
                        )
                    slope, fixed = np.polyfit(LENGTHS_SECONDS, medians, 1)
                    costs.append(
                        {
                            "Caller": label,
                            "Effect": effect,
                            "Fixed (ms)": round(float(fixed), 1),
                            "Per second of audio (ms)": round(float(slope), 2),
                        }
                    )
    return rows, costs


def _time_requests(caller: Caller, effect: str, source: Path, output: Path, repeats: int) -> Row:
    samples = []
    stuck_before = caller.stuck_loads
    for _ in range(repeats):
        start = time.perf_counter()
        caller.ask(effect, source, output)
        samples.append(time.perf_counter() - start)
    return {**milliseconds(samples), "Stuck loads": caller.stuck_loads - stuck_before}


def profile_batches(plugin_path: Path) -> list[Row]:
    """Measure requests per second with one worker, and with one per core."""
    rows: list[Row] = []
    cores = os.process_cpu_count() or 1
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        source = folder / "in.wav"
        write_noise(source, BATCH_SECONDS)
        for label, make in _callers(plugin_path).items():
            if label == Isolation.RESET_INSTANCE:
                continue
            for effect in _SETTINGS:
                for workers in sorted({1, cores}):
                    row = _time_batch(make, effect, source, workers)
                    rows.append({"Caller": label, "Effect": effect, "Workers": workers, **row})
    return rows


def _time_batch(make: Callable[[], Caller], effect: str, source: Path, workers: int) -> Row:
    callers = [make() for _ in range(workers)]
    outputs = [source.with_name(f"out-{number}.wav") for number in range(workers)]
    count = max(_BATCH_REQUESTS, _BATCH_REQUESTS_PER_WORKER * workers)
    remaining: Iterator[int] = iter(range(count))

    def ask(number: int) -> None:
        callers[number].ask(effect, source, outputs[number])

    def work(number: int) -> None:
        for _ in remaining:  # the workers share one queue
            ask(number)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(ask, range(workers)))  # start every worker before the clock
        start = time.perf_counter()
        list(pool.map(work, range(workers)))
        elapsed = time.perf_counter() - start
    for caller in callers:
        caller.close()
    return {
        "Requests per second": round(count / elapsed, 1),
        "Requests": count,
        "Stuck loads": sum(caller.stuck_loads for caller in callers),
    }


def profile_stages(plugin_path: Path, repeats: int) -> list[Row]:
    """Split the time of a fresh process into stages, for one 3 s Chorus request."""
    samples: dict[str, list[float]] = {}
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        source, marks = folder / "in.wav", folder / "marks.json"
        write_noise(source, BATCH_SECONDS)
        paths = {"input_path": str(source), "output_path": str(folder / "out.wav")}
        line = json.dumps({**paths, "effect": "Chorus", "settings": _SETTINGS["Chorus"]})
        command = [sys.executable, "-m", "surge_driver.stages", str(marks), str(plugin_path)]
        for _ in range(repeats):
            code = STUCK_EXIT_CODE
            while code == STUCK_EXIT_CODE:
                start = time.monotonic()
                done = subprocess.run(command, input=line, stdout=subprocess.PIPE, text=True)
                end, code = time.monotonic(), done.returncode
            done.check_returncode()
            found = json.loads(marks.read_text(encoding="utf-8"))
            spent: dict[str, float] = found["spent"]
            stages = {
                "Python start": found["started"] - start,
                "imports": found["imported"] - found["started"],
                **spent,
                "the rest": found["done"] - found["imported"] - sum(spent.values()),
                "process exit": end - found["done"],
                "total": end - start,
            }
            for stage, seconds in stages.items():
                samples.setdefault(stage, []).append(seconds)
    return [{"Stage": stage, **milliseconds(values)} for stage, values in samples.items()]
