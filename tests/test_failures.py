"""What callers see when something goes wrong. These do not need the plug-in."""

import sys
from pathlib import Path

import numpy as np
import pytest
from conftest import request_line

from surge_driver.audio import write_stereo
from surge_driver.loading import STUCK_EXIT_CODE
from surge_driver.profile import _start_process
from surge_driver.renderer import InProcessRenderer, answer_in_new_process

NO_PLUGIN = Path("/no-such-plugin.vst3")


def test_profile_passes_on_a_stuck_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller that retries on the stuck exit code must see it from `profile` too."""
    stuck = tmp_path / "stuck"
    stuck.write_text(f"#!/bin/sh\nexit {STUCK_EXIT_CODE}\n", encoding="utf-8")
    stuck.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(stuck))
    with pytest.raises(SystemExit) as stopped:
        _start_process(NO_PLUGIN)
    assert stopped.value.code == STUCK_EXIT_CODE


def test_a_crash_after_writing_leaves_no_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process can write its file, reply, and then die while the plug-in shuts down."""
    crash = tmp_path / "crash"
    crash.write_text(
        f"""#!{sys.executable}
import json, os, pathlib, sys
output = json.load(sys.stdin)["output_path"]
pathlib.Path(output).write_bytes(b"new")
print(json.dumps({{"ok": True, "output_path": output, "output_sha256": "0" * 64, "frames": 1,
    "sample_rate_hz": 48000, "effect": "EQ", "settings": [], "load_attempts": 1}}), flush=True)
os._exit(3)
""",
        encoding="utf-8",
    )
    crash.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(crash))
    line = request_line(tmp_path / "in.wav", tmp_path / "out.wav", "EQ")
    reply = answer_in_new_process(line, NO_PLUGIN)
    assert not reply.ok
    assert reply.error == "the render process exited with code 3"
    assert [path.name for path in tmp_path.iterdir()] == ["crash"]


@pytest.mark.parametrize("fresh_process", [True, False])
def test_a_failed_render_leaves_no_old_output(tmp_path: Path, *, fresh_process: bool) -> None:
    """An older file at the output path would look like the result. The input must survive."""
    source, output = tmp_path / "in.wav", tmp_path / "out.wav"
    write_stereo(source, np.zeros((2, 64), np.float32), 48_000)

    def answer(line: str) -> bool:
        if fresh_process:
            return answer_in_new_process(line, NO_PLUGIN).ok
        return InProcessRenderer(NO_PLUGIN, reuse_instance=False).answer(line).ok

    for some_input in (source, tmp_path / "missing.wav"):
        output.write_bytes(b"old")
        assert not answer(request_line(some_input, output, "EQ"))
        assert not output.exists()
    assert not answer(request_line(source, source, "EQ"))
    assert source.exists()
