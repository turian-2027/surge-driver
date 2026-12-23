"""Answer requests, in a fresh process, a fresh plug-in instance or a reused one."""

import gc
import subprocess
import sys
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from surge_driver.audio import read_stereo, write_stereo
from surge_driver.wire import Failed, Rendered, Reply, Request, parse_reply, parse_request, to_line

if TYPE_CHECKING:
    from surge_driver.engine import SurgeEffects

_PROCESS_TIMEOUT_SECONDS = 600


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
            return self._render(parse_request(line))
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
        return Rendered(
            output_path=request.output_path,
            output_sha256=write_stereo(Path(request.output_path), output, rate),
            sample_rate_hz=rate,
            frames=output.shape[1],
            effect=request.effect,
            settings=engine.settings(),
        )


def answer_in_new_process(line: str, plugin_path: Path) -> Reply:
    """Answer one request line in a new process."""
    try:
        request = to_line(parse_request(line))
        command = [sys.executable, "-m", "surge_driver", "--plugin", str(plugin_path), "render"]
        done = subprocess.run(
            command,
            input=request,
            stdout=subprocess.PIPE,
            text=True,
            timeout=_PROCESS_TIMEOUT_SECONDS,
            check=False,
        )
        reply = parse_reply(done.stdout) if done.stdout else None
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return Failed(f"{type(error).__name__}: {error}")
    if reply is None or (reply.ok and done.returncode != 0):
        return Failed(f"the render process exited with code {done.returncode}")
    return reply
