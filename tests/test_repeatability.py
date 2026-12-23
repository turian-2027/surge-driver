"""Which effects give the same bytes every time, and from which starting point.

`repeatable_effects.json` lists the effects we rely on. An effect that varies is only reported,
unless it is on that list.
"""

import json
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import level_db, read_output, render, report, request_line, serve, synthetic_sound

from surge_driver.audio import Audio
from surge_driver.engine import AIRWINDOWS, BLOCK_FRAMES
from surge_driver.wire import Rendered

LISTED: dict[str, list[str]] = json.loads(
    Path(__file__).with_name("repeatable_effects.json").read_text(encoding="utf-8")
)
IN_PROCESS = ("fresh-instance", "reset-instance")
STEPS = ("first", "again", "after a long echo", "after an odd length")
KNOB_RAW = 0.7  # wakes noise and modulation that the defaults leave off


class Case(NamedTuple):
    """One effect at one group of settings."""

    effect: str
    variant: str


class Setup(NamedTuple):
    """The fresh-process renders that everything else is compared with."""

    source: Path
    odd_source: Path
    folder: Path
    settings: dict[Case, dict[int, float]]
    hashes: dict[Case, tuple[str, str]]
    echo: str


def _slug(*parts: str) -> str:
    return "-".join(parts).replace(" ", "_")


def _long_echo(source: Path, folder: Path, delay: Rendered) -> str:
    knobs = {setting.name: setting.index for setting in delay.settings if setting.index % 5 == 0}
    feedback, mix = (
        next(index for name, index in knobs.items() if name.endswith(ending))
        for ending in ("Feedback", "Mix")
    )
    settings = {feedback: 0.9, mix: 1.0}
    output = folder / "echo.wav"
    line = request_line(source, output, "Delay", settings=settings, tail_seconds=2)
    render(line)
    audio = read_output(output)
    assert level_db(audio[:, -4800:], audio) > -40, "the echo must still sound at the end"
    return line


@pytest.fixture(scope="module")
def setup(
    make_input: Callable[[str, Audio], Path], tmp_path_factory: pytest.TempPathFactory
) -> Setup:
    """Render every case in two fresh processes. The second pass starts after the first ends."""
    folder = tmp_path_factory.mktemp("repeat")
    source = make_input("repeat", synthetic_sound())
    odd_source = make_input("odd", synthetic_sound(47 * BLOCK_FRAMES + 7))
    settings: dict[Case, dict[int, float]] = {}

    def once(case: Case, attempt: str) -> Rendered:
        output = folder / f"{_slug(case.effect, case.variant, attempt)}.wav"
        return render(request_line(source, output, case.effect, settings=settings[case]))

    with ThreadPoolExecutor(4) as pool:
        settings.update({Case(effect, "defaults"): {} for effect in _effect_names()})
        defaults = dict(zip(settings, pool.map(lambda c: once(c, "1"), settings), strict=True))
        moved = {}
        for case, reply in defaults.items():
            knobs = [setting.index for setting in reply.settings if setting.index % 5 == 0]
            # In Airwindows, knob 0 picks one of many effects, which then renames the others.
            chosen = knobs[:1] if case.effect == AIRWINDOWS else knobs
            moved[Case(case.effect, f"knobs at {KNOB_RAW}")] = dict.fromkeys(chosen, KNOB_RAW)
        settings.update(moved)
        first = defaults | dict(zip(moved, pool.map(lambda c: once(c, "1"), moved), strict=True))
        second = dict(zip(first, pool.map(lambda c: once(c, "2"), first), strict=True))
    _report_precision(first, settings)
    hashes = {case: (first[case].output_sha256, second[case].output_sha256) for case in first}
    echo = _long_echo(source, folder, first[Case("Delay", "defaults")])
    return Setup(source, odd_source, folder, settings, hashes, echo)


def _effect_names() -> list[str]:
    command = [sys.executable, "-m", "surge_driver", "probe"]
    names: list[str] = json.loads(subprocess.check_output(command, timeout=120))["effects"]
    return names


def _report_precision(first: dict[Case, Rendered], settings: dict[Case, dict[int, float]]) -> None:
    rows = []
    for case, asked in settings.items():
        used = {setting.index: setting.raw for setting in first[case].settings}
        errors = {index: abs(used[index] - raw) for index, raw in asked.items()}
        if errors:
            exact = sum(error < 1e-6 for error in errors.values())
            rows.append({"Effect": case.effect, "Knobs": len(errors), "Exact to 1e-6": exact,
                         "Rounded to a step": len(errors) - exact})
    report("precision", f"Knobs that report back the raw value {KNOB_RAW}", rows)


def _check_list(mode: str, same: dict[Case, bool]) -> None:
    effects = {case.effect for case in same}
    assert set(LISTED[mode]) <= effects, "the list names an effect that does not exist"
    changed = [case for case, ok in same.items() if not ok and case.effect in LISTED[mode]]
    assert not changed, f"listed as repeatable for {mode}, but the bytes changed: {changed}"


def test_fresh_processes(setup: Setup) -> None:
    """The same request in two new processes should give the same file."""
    rows = []
    for case, (one, two) in setup.hashes.items():
        difference = "-"
        if one != two:
            first, second = (
                read_output(setup.folder / f"{_slug(case.effect, case.variant, attempt)}.wav")
                for attempt in ("1", "2")
            )
            difference = f"{level_db(first - second, first):.1f}"
        rows.append({"Effect": case.effect, "Settings": case.variant,
                     "Identical": "yes" if one == two else "no", "Difference (dB)": difference})
    report("fresh-process", "Two renders in fresh processes", rows)
    _check_list("fresh-process", {case: one == two for case, (one, two) in setup.hashes.items()})


@pytest.mark.parametrize("mode", IN_PROCESS)
def test_renders_that_share_a_process(setup: Setup, mode: str) -> None:
    """An earlier render must not leak into a later one."""

    def sequence(case: Case) -> list[bool]:
        output = setup.folder / f"{_slug(case.effect, case.variant, mode)}.wav"
        same, odd = (
            request_line(source, output, case.effect, settings=setup.settings[case])
            for source in (setup.source, setup.odd_source)
        )
        echo = json.dumps({**json.loads(setup.echo), "output_path": f"{output}.echo.wav"})
        replies = serve([same, same, echo, same, odd, same], mode)
        assert all(isinstance(reply, Rendered) for reply in replies), replies
        hashes = [reply.output_sha256 for reply in replies if isinstance(reply, Rendered)]
        return [hashes[i] == setup.hashes[case][0] for i in (0, 1, 3, 5)]

    with ThreadPoolExecutor(4) as pool:
        matches = dict(zip(setup.hashes, pool.map(sequence, setup.hashes), strict=True))
    rows = []
    for case, steps in matches.items():
        stable = setup.hashes[case][0] == setup.hashes[case][1]
        cells = ["yes" if ok else "no" if stable else "varies anyway" for ok in steps]
        rows.append({"Effect": case.effect, "Settings": case.variant,
                     **dict(zip(STEPS, cells, strict=True))})
    report(mode, f"Same bytes as a fresh process, with {mode}", rows)
    _check_list(mode, {case: all(steps) for case, steps in matches.items()})
