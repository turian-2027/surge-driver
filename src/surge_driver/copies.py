"""Make the plug-in once, and play each file in a new copy of the process that made it.

A copy starts where a fresh process is once it has made its plug-in. It plays one file and ends, so
no file can hear an earlier one. copies.c explains how a copy keeps the plug-in's message thread.
"""

import ctypes
import faulthandler
import gc
import os
import secrets
import select
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import NoReturn, TextIO

from surge_driver.loading import STUCK_EXIT_CODE
from surge_driver.renderer import LOAD_ATTEMPTS, RENDER_ERRORS, failed, render_request
from surge_driver.seeding import check_seed_is_in_use, seeded_environment
from surge_driver.wire import Failed, Reply, Request, parse_reply, parse_request, to_line

_SECONDS = 60  # for one file
_MORE_SECONDS = 30  # for a file and all the rest, such as making the plug-in before the first


class CopyingProcess:
    """Another process, which makes the plug-in once and answers from copies of itself."""

    def __init__(self, plugin_path: Path, seconds: float = _SECONDS) -> None:
        self._command = [sys.executable, "-m", "surge_driver", "--plugin", str(plugin_path)]
        self._command += ["copies", "--seconds", str(seconds)]
        self._seconds = seconds
        self.process: subprocess.Popen[str] | None = None

    def render(self, request: Request) -> Reply:
        """Play one file in a copy. Start the process first, and again if it gets stuck."""
        # Copies would all draw the same random numbers. So a request without a seed gets one.
        seed = secrets.randbits(32) if request.seed is None else request.seed
        line = to_line(replace(request, seed=seed))
        for attempt in range(1, LOAD_ATTEMPTS + 1):
            process = self.process = self.process or self._start()
            if answer := self._ask(process, line):
                reply = parse_reply(answer)
                return replace(reply, load_attempts=attempt) if reply.ok else reply
            self.process = None
            if process.wait() != STUCK_EXIT_CODE:
                break
        return Failed(f"the process that makes the copies exited with code {process.returncode}")

    def _start(self) -> subprocess.Popen[str]:
        return subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=seeded_environment(0, copies=True),
            start_new_session=True,  # so that we can stop it together with its copy
        )

    def _ask(self, process: subprocess.Popen[str], line: str) -> str:
        assert process.stdin is not None and process.stdout is not None
        with suppress(BrokenPipeError):  # it has ended, and its exit code says why
            process.stdin.write(f"{line}\n")
            process.stdin.flush()
        if not select.select([process.stdout], [], [], self._seconds + _MORE_SECONDS)[0]:
            self.process = None
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise TimeoutError("the process that makes the copies hangs, and was stopped")
        return process.stdout.readline()

    def close(self) -> None:
        """End its input, which ends the process."""
        if self.process is not None:
            self.process.communicate()


def answer_in_copies(
    plugin_path: Path, seconds: float, lines: Iterable[str], out: TextIO
) -> NoReturn:
    """Answer each line in a copy of this process, and end it."""
    original, code = _Original(plugin_path, seconds), 1
    try:
        for line in lines:
            print(to_line(original.answer(parse_request(line))), file=out, flush=True)
        code = 0
    finally:
        if code != 0:
            traceback.print_exc()
        # Python itself would take the plug-in down, and wait forever for the thread that we hold.
        os._exit(code)


class _Original:
    """This process, whose plug-in never plays."""

    def __init__(self, plugin_path: Path, seconds: float) -> None:
        import pedalboard.io  # noqa: F401  here, so that no copy has to import it

        from surge_driver.engine import PluginError, SurgeEffects

        check_seed_is_in_use()
        self._seconds = seconds
        self._engine = SurgeEffects(plugin_path)
        self._engine.wait = self._wait_for_messages
        self._preloaded = ctypes.CDLL(None)
        self._preloaded.surge_driver_use_seed.argtypes = [ctypes.c_uint64]
        if self._preloaded.surge_driver_find_generators() < 1:
            raise PluginError("found no random generator in the plug-in, so no copy could seed it")
        self._make_copy = ctypes.CFUNCTYPE(ctypes.c_int)(self._fork)  # C calls it, so keep it
        self._preloaded.surge_driver_hold(self._make_copy)
        # Collecting garbage would write to memory that a copy otherwise shares with us.
        gc.collect()
        gc.freeze()
        gc.disable()

    def answer(self, request: Request) -> Reply:
        """Play one file in a copy, and wait until the copy has ended."""
        self._request, start = request, time.monotonic()
        answer, self._reply = os.pipe()
        copy: int = self._preloaded.surge_driver_copy()
        os.close(self._reply)
        with os.fdopen(answer, encoding="utf-8") as pipe:
            line = pipe.read()
        if copy == -1:
            return Failed("this process could not copy itself")
        code = os.waitstatus_to_exitcode(os.waitpid(copy, 0)[1])
        if code == 0:
            return parse_reply(line)
        if time.monotonic() - start >= self._seconds:
            return Failed(f"the copy hung, and was stopped after {self._seconds:g} s")
        return Failed(f"the copy exited with code {code}")

    def _fork(self) -> int:
        """Run on the plug-in's message thread, the only one that the copy keeps."""
        try:
            copy = os.fork()
        except OSError:
            traceback.print_exc()
            return -1
        if copy == 0:
            try:
                if self._preloaded.surge_driver_own_sockets() != 0:
                    os._exit(1)
                threading.Thread(target=self._play_and_end, daemon=True).start()
            except RuntimeError:  # no thread, so nobody would play or answer
                traceback.print_exc()
                os._exit(1)
        return copy

    def _play_and_end(self) -> None:
        """Run on a new thread of the copy."""
        code = 1
        # Its own thread prints where we hang, and ends this copy, even if Python cannot go on.
        faulthandler.dump_traceback_later(self._seconds, exit=True)
        try:
            self._preloaded.surge_driver_pass_for_maker()
            self._preloaded.surge_driver_use_seed(self._request.seed)
            with os.fdopen(self._reply, "w", encoding="utf-8") as pipe:
                pipe.write(to_line(self._play()))
            code = 0
        finally:
            if code != 0:
                traceback.print_exc()
            os._exit(code)  # nothing of the plug-in is taken down, because it was never ours

    def _play(self) -> Reply:
        try:
            return render_request(self._request, lambda: self._engine)
        except RENDER_ERRORS as error:
            return failed(error)

    def _wait_for_messages(self) -> None:
        if self._preloaded.surge_driver_wait_for_messages() != 0:
            raise RuntimeError("the plug-in's message thread did not finish in time")
