"""Answer requests, in a fresh process, a fresh plug-in instance or a reused one."""

import gc
import subprocess
import sys
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from surge_driver.audio import read_stereo, write_stereo
from surge_driver.loading import STUCK_EXIT_CODE
from surge_driver.seeding import check_seed_is_in_use, seeded_environment
from surge_driver.wire import (
    Failed,
    Rendered,
    Reply,
    Request,
    RequestError,
    parse_reply,
    parse_request,
    to_line,
)

if TYPE_CHECKING:
    from surge_driver.engine import SurgeEffects

_PROCESS_TIMEOUT_SECONDS = 600
_LOAD_ATTEMPTS = 3


class Isolation(StrEnum):
    """What each request starts from."""

    FRESH_PROCESS = "fresh-process"
    FRESH_INSTANCE = "fresh-instance"
    RESET_INSTANCE = "reset-instance"


class InProcessRenderer:
    """Renders in this process."""

    def __init__(self, plugin_path: Path, *, reuse_instance: bool) -> None:
        self._plugin_path = plugin_path
        self._reuse_instance = reuse_instance
        self._engine: SurgeEffects | None = None

    def engine(self) -> "SurgeEffects":
        """The instance for the next render."""
        from surge_driver.engine import SurgeEffects

        if self._engine is None or not self._reuse_instance:
            self.close()
            self._engine = SurgeEffects(self._plugin_path)
        return self._engine

    def close(self) -> None:
        """Drop the instance. pedalboard keeps it in a reference cycle, so collect it now."""
        self._engine = None
        gc.collect()

    def answer(self, line: str) -> Reply:
        """Answer one request line. A failed render also drops the instance."""
        try:
            request = parse_request(line)
            if request.seed is not None:
                raise RequestError("a seed needs `serve --isolation fresh-process`")
            check_seed_is_in_use()
            _discard_old_output(request)
            return self._render(request)
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            self.close()
            return Failed(f"{type(error).__name__}: {error}")

    def _render(self, request: Request) -> Rendered:
        audio, rate = read_stereo(Path(request.input_path))
        tail_frames = round(request.tail_seconds * rate)
        audio = np.pad(audio, ((0, 0), (0, tail_frames)))
        engine = self.engine()
        engine.load(request.effect, request.settings, rate)
        output = engine.render(audio, rate)
        settings = engine.settings()  # read before writing, so that no file is left without a reply
        return Rendered(
            output_path=request.output_path,
            output_sha256=write_stereo(Path(request.output_path), output, rate),
            sample_rate_hz=rate,
            frames=output.shape[1],
            effect=request.effect,
            settings=settings,
        )


def _discard_old_output(request: Request) -> None:
    """Remove an older output file, so that a failed render cannot leave one that looks new."""
    source, output = Path(request.input_path), Path(request.output_path)
    if source.exists() and output.exists() and output.samefile(source):
        raise ValueError("the output path is the input file")
    output.unlink(missing_ok=True)


def answer_in_new_process(line: str, plugin_path: Path) -> Reply:
    """Answer one request line in a new process.

    The process writes to a temporary name. The file gets its real name only once the process has
    ended well.
    """
    try:
        request = parse_request(line)
        _discard_old_output(request)
        output = Path(request.output_path)
        unfinished = output.with_name(output.name + ".unfinished")
        try:
            reply = _render_in_new_process(
                to_line(replace(request, output_path=str(unfinished), seed=None)),
                plugin_path,
                seeded_environment(request.seed),
            )
            if reply.ok:
                unfinished.replace(output)
                return replace(reply, output_path=request.output_path)
            return reply
        finally:
            unfinished.unlink(missing_ok=True)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return Failed(f"{type(error).__name__}: {error}")


def _render_in_new_process(
    request: str, plugin_path: Path, environment: dict[str, str] | None
) -> Reply:
    """Start a process, and another if it gets stuck while loading.

    A stuck process has not touched any audio yet. Each one says so on stderr, and the reply counts
    them.
    """
    attempts = 1
    done = _run_render(request, plugin_path, environment)
    while done.returncode == STUCK_EXIT_CODE and attempts < _LOAD_ATTEMPTS:
        attempts += 1
        done = _run_render(request, plugin_path, environment)
    reply = parse_reply(done.stdout) if done.stdout else None
    if reply is None or (reply.ok and done.returncode != 0):
        return Failed(f"the render process exited with code {done.returncode}")
    return replace(reply, load_attempts=attempts) if reply.ok else reply


def _run_render(
    request: str, plugin_path: Path, environment: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "surge_driver", "--plugin", str(plugin_path), "render"],
        input=request,
        stdout=subprocess.PIPE,
        text=True,
        timeout=_PROCESS_TIMEOUT_SECONDS,
        env=environment,
        check=False,
    )
