"""A copy of one process plays every file exactly as a fresh process does.

Each case has a seed, so that random effects can be compared, too.
"""

import json
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from conftest import (
    RATE_HZ,
    airwindows_settings,
    render,
    report,
    request_line,
    serve,
    synthetic_sound,
)
from test_repeatability import cases_of_every_effect
from test_seed import GALACTIC

from surge_driver import copies
from surge_driver.audio import Audio
from surge_driver.cli import DEFAULT_PLUGIN
from surge_driver.copies import CopyingProcess
from surge_driver.engine import AIRWINDOWS
from surge_driver.wire import Failed, Rendered, Request, parse_request

SEEDS = (7, 4_000_000_000)
AT_ONCE = 8
OTHERS = 50
# Surge never clears the memory that these read, so fresh processes may differ, too.
UNCLEARED = ("Vocoder", "Audio Input")
# Its first position in a buffer of delays is a number that it never sets. So these hear whether a
# copy gets empty memory, as a fresh process does.
STAR_CHILD = (
    {"Sustain": 1.0, "Grain": 0.7, "Mix": 1.0},
    {"Sustain": 1.0, "Grain": 1.0, "Mix": 1.0},
)

Heard = tuple[str, tuple[Any, ...]]


def _heard(reply: object) -> Heard:
    assert isinstance(reply, Rendered), reply
    return reply.output_sha256, reply.settings


def _to(line: str, output: Path) -> str:
    return json.dumps({**json.loads(line), "output_path": str(output)})


def _serve_all(lines: list[str], folder: Path, isolation: str) -> list[Heard]:
    """Play every line in one `serve`, each to its own file."""
    outputs = (folder / f"{number}.wav" for number in range(len(lines)))
    folder.mkdir()
    moved = [_to(line, output) for line, output in zip(lines, outputs, strict=True)]
    replies = serve(moved, isolation, seconds=300)
    return [_heard(reply) for reply in replies]


@pytest.fixture(scope="module")
def lines(
    make_input: Callable[[str, Audio], Path], tmp_path_factory: pytest.TempPathFactory
) -> dict[str, str]:
    """One request for every effect at each group of settings, each with a seed."""
    folder = tmp_path_factory.mktemp("copies")
    source, output = make_input("copies", synthetic_sound()), folder / "unused.wav"
    # Reading a longer file leaves more used memory behind, and Star Child can lose a first sample.
    long = synthetic_sound(3 * RATE_HZ)
    long[:, 0] = 0.9
    long_source = make_input("copies-long", long)
    cases = {
        f"{case.effect}, {case.variant}": (source, case.effect, values)
        for case, values in cases_of_every_effect(source, folder).items()
    }
    galactic = airwindows_settings("Galactic", GALACTIC)
    cases[f"{AIRWINDOWS}, Galactic"] = (source, AIRWINDOWS, galactic)
    for number, knobs in enumerate(STAR_CHILD, 1):
        star_child = airwindows_settings("Star Child", knobs)
        cases[f"{AIRWINDOWS}, Star Child {number}"] = (long_source, AIRWINDOWS, star_child)
    return {
        f"{name}, seed {seed}": request_line(sound, output, effect, settings=values, seed=seed)
        for name, (sound, effect, values) in cases.items()
        for seed in SEEDS
    }


@pytest.fixture(scope="module")
def fresh(lines: dict[str, str], tmp_path_factory: pytest.TempPathFactory) -> dict[str, Heard]:
    """What a fresh process plays. Two of them must agree, or the case can show nothing."""
    folder = tmp_path_factory.mktemp("fresh")

    def play(name: str) -> tuple[Heard, Heard]:
        output = folder / f"{sorted(lines).index(name)}.wav"
        first, second = (_heard(render(_to(lines[name], output))) for _ in range(2))
        return first, second

    with ThreadPoolExecutor(4) as pool:
        played = dict(zip(lines, pool.map(play, lines), strict=True))
    vary = [name for name, (first, second) in played.items() if first != second]
    assert all(name.startswith(UNCLEARED) for name in vary), "these differ in fresh processes"
    return {name: first for name, (first, second) in played.items() if name not in vary}


def test_a_copy_plays_what_a_fresh_process_plays(
    lines: dict[str, str], fresh: dict[str, Heard], tmp_path: Path
) -> None:
    """The first copy, a copy after 50 others, and eight copies at once must change nothing."""
    names = list(fresh)

    def alone(number: int) -> Heard:
        (heard,) = _serve_all([lines[names[number]]], tmp_path / f"alone-{number}", "copy")
        return heard

    def in_turn(worker: int) -> dict[str, list[Heard]]:
        """Every case twice, from another start for each worker."""
        start = worker * len(names) // AT_ONCE
        order = names[start:] + names[:start]
        heard = _serve_all(
            [lines[name] for name in order * 2], tmp_path / f"turn-{worker}", "copy"
        )
        return {name: [heard[n], heard[n + len(order)]] for n, name in enumerate(order)}

    assert len(names) > OTHERS
    with ThreadPoolExecutor(AT_ONCE) as pool:
        first = dict(zip(names, pool.map(alone, range(len(names))), strict=True))
        turns = list(pool.map(in_turn, range(AT_ONCE)))
    rows, wrong = [], []
    for name in names:
        cells = {
            "First copy": [first[name]],
            "Eight at once": [turn[name][0] for turn in turns],
            f"After {len(names)} others": [turn[name][1] for turn in turns],
        }
        row = {"Case": name}
        for where, heard in cells.items():
            differ = sum(one != fresh[name] for one in heard)
            row[where] = f"{differ} differ" if differ else "identical"
        rows.append(row)
        if any(cell.endswith("differ") for cell in row.values()):
            wrong.append(name)
    report("copies", "How many copies differ from a fresh process", rows)
    assert not wrong


def test_this_comparison_hears_an_earlier_file(
    lines: dict[str, str], fresh: dict[str, Heard], tmp_path: Path
) -> None:
    """If one plug-in played every file, the comparison would notice. So it can fail.

    One plug-in takes no seed. So this keeps the cases that play the same file with either seed. In
    those, only an earlier file can make a difference.
    """
    first, second = (f", seed {seed}" for seed in SEEDS)
    names = [
        name
        for name in fresh
        if name.endswith(first) and fresh.get(name.removesuffix(first) + second) == fresh[name]
    ]
    assert len(names) > OTHERS
    unseeded = [json.dumps({**json.loads(lines[name]), "seed": None}) for name in names]
    heard = _serve_all(unseeded, tmp_path / "shared", "reset-instance")
    assert any(one != fresh[name] for name, one in zip(names, heard, strict=True))


def test_hundreds_of_copies_do_not_fill_a_socket(
    lines: dict[str, str], fresh: dict[str, Heard], tmp_path: Path
) -> None:
    """Each change of effect sends a message that nobody reads. One socket for all was full at 277.

    The plug-in starts with Delay, so asking for Delay sends none.
    """
    name = next(name for name in fresh if not name.startswith("Delay"))
    assert set(_serve_all([lines[name]] * 400, tmp_path / "many", "copy")) == {fresh[name]}


def test_no_seed_still_gives_another_draw(lines: dict[str, str], tmp_path: Path) -> None:
    """Every copy starts from the same state, so without this they would all draw the same."""
    line = lines[f"Airwindows, Galactic, seed {SEEDS[0]}"]
    unseeded = json.dumps({**json.loads(line), "seed": None})
    first, second = _serve_all([unseeded] * 2, tmp_path / "unseeded", "copy")
    assert first != second


@pytest.fixture
def hanging(lines: dict[str, str], tmp_path: Path) -> Request:
    """A request that nobody can finish, because its input is a pipe that nobody writes to."""
    pipe = tmp_path / "pipe.wav"
    os.mkfifo(pipe)
    request = {**json.loads(next(iter(lines.values()))), "input_path": str(pipe)}
    return parse_request(json.dumps(request))


@pytest.fixture
def copying() -> Iterator[CopyingProcess]:
    """A process that makes copies, for a test that breaks one of them."""
    process = CopyingProcess(DEFAULT_PLUGIN)
    yield process
    process.close()


def _children(process_id: int) -> list[int]:
    tasks = Path(f"/proc/{process_id}/task").glob("*/children")
    return [int(child) for task in tasks for child in task.read_text().split()]


def _kill_the_copy(copying: CopyingProcess) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        process = copying.process
        if process is not None and (found := _children(process.pid)):
            os.kill(found[0], signal.SIGKILL)
            return
        time.sleep(0.01)


def test_a_copy_that_dies_costs_only_its_own_file(
    lines: dict[str, str],
    fresh: dict[str, Heard],
    copying: CopyingProcess,
    hanging: Request,
    tmp_path: Path,
) -> None:
    """The next file must get its own reply, from a new copy of the same process."""
    name = next(iter(fresh))
    threading.Thread(target=_kill_the_copy, args=(copying,)).start()
    assert copying.render(hanging) == Failed("the copy exited with code -9")
    process = copying.process
    line = _to(lines[name], tmp_path / "next.wav")
    assert _heard(copying.render(parse_request(line))) == fresh[name]
    assert copying.process is process


def test_the_process_ends_when_nobody_listens(
    lines: dict[str, str], copying: CopyingProcess, tmp_path: Path
) -> None:
    """If `serve` is killed, the process that it started must not stay behind forever."""
    line = _to(next(iter(lines.values())), tmp_path / "heard.wav")
    copying.render(parse_request(line))
    process, copying.process = copying.process, None
    assert process is not None and process.stdin is not None and process.stdout is not None
    process.stdout.close()
    process.stdin.write(f"{line}\n")
    process.stdin.flush()
    assert process.wait(timeout=10) == 1
    process.stdin.close()


def test_nobody_waits_for_a_process_that_hangs(
    lines: dict[str, str],
    fresh: dict[str, Heard],
    hanging: Request,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A copy ends itself after its limit. We stop the process that makes them, and start another.

    Either way, the next file must get its own reply.
    """
    name = next(iter(fresh))
    line = _to(lines[name], tmp_path / "next.wav")
    copying = CopyingProcess(DEFAULT_PLUGIN, seconds=1)
    assert copying.render(hanging) == Failed("the copy hung, and was stopped after 1 s")
    assert _heard(copying.render(parse_request(line))) == fresh[name]
    process = copying.process
    assert process is not None
    monkeypatch.setattr(copies, "_MORE_SECONDS", 0)
    os.kill(process.pid, signal.SIGSTOP)
    with pytest.raises(TimeoutError, match="hangs"):
        copying.render(parse_request(line))
    assert process.returncode == -signal.SIGKILL
    monkeypatch.undo()
    assert _heard(copying.render(parse_request(line))) == fresh[name]
    copying.close()
