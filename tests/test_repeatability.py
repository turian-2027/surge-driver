"""Which effects give the same bytes every time, and from which starting point.

`repeatable_effects.json` lists the effects we rely on. An effect that varies is only reported,
unless it is on that list.
"""

import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import (
    Run,
    level_db,
    read_output,
    render,
    report,
    request_line,
    synthetic_sound,
    try_serve,
)

from surge_driver.audio import Audio
from surge_driver.engine import AIRWINDOWS, BLOCK_FRAMES
from surge_driver.wire import Rendered, Reply

LISTED: dict[str, list[str]] = json.loads(
    Path(__file__).with_name("repeatable_effects.json").read_text(encoding="utf-8")
)
STEPS = ("First", "Again", "After a long echo", "After an odd length")
KNOB_RAW = 0.7  # wakes noise and modulation that the defaults leave off
IDENTICAL = "identical"

Summary = dict[str, dict[str, str]]


class Case(NamedTuple):
    """One effect at one group of settings."""

    effect: str
    variant: str


class Setup(NamedTuple):
    """Two fresh-process renders of every case, which everything else is compared with."""

    source: Path
    odd_source: Path
    folder: Path
    settings: dict[Case, dict[int, float]]
    first: dict[Case, Run]
    second: dict[Case, Run]
    echo: str

    def output(self, case: Case, attempt: str) -> Path:
        """Where one render of a case goes."""
        return _output(self.folder, case, attempt)


def _output(folder: Path, case: Case, attempt: str) -> Path:
    return folder / f"{case.effect}-{case.variant}-{attempt}.wav".replace(" ", "_")


def _problem(run: Run) -> str | None:
    """Say what went wrong with a run, if anything did."""
    if run.status != "ok":
        return run.status
    errors = [reply.error for reply in run.replies if not isinstance(reply, Rendered)]
    return f"fails: {errors[0]}" if errors else None


def _compare(reply: Reply, reference: Reply) -> str:
    """Return "identical", or how loud the difference is next to the louder of the two."""
    assert isinstance(reply, Rendered) and isinstance(reference, Rendered)
    used, expected_settings = (
        {setting.index: setting.raw for setting in rendered.settings}
        for rendered in (reply, reference)
    )
    if used != pytest.approx(expected_settings, abs=1e-6):  # the plug-in rounds the last bit
        return "used other settings"
    paths = Path(reply.output_path), Path(reference.output_path)
    if paths[0].read_bytes() == paths[1].read_bytes():
        return IDENTICAL
    sound, expected = (read_output(path) for path in paths)
    louder = max(sound, expected, key=lambda audio: level_db(audio, expected))
    return f"{level_db(sound - expected, louder):.1f} dB"


def _knobs(run: Run) -> list[int]:
    settings = [s for reply in run.replies if isinstance(reply, Rendered) for s in reply.settings]
    return [setting.index for setting in settings if setting.index % 5 == 0]


def _long_echo(source: Path, folder: Path) -> str:
    output = folder / "echo.wav"
    delay = render(request_line(source, output, "Delay")).settings
    feedback, mix = (
        next(s.index for s in delay if s.index % 5 == 0 and s.name.endswith(ending))
        for ending in ("Feedback", "Mix")
    )
    settings = {feedback: 0.9, mix: 1.0}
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
    command = [sys.executable, "-m", "surge_driver", "probe"]
    effects = json.loads(subprocess.check_output(command, timeout=20))["effects"]
    settings: dict[Case, dict[int, float]] = {Case(effect, "defaults"): {} for effect in effects}

    def render_all(cases: list[Case], attempt: str) -> dict[Case, Run]:
        def once(case: Case) -> Run:
            output = _output(folder, case, attempt)
            line = request_line(source, output, case.effect, settings=settings[case])
            return try_serve([line], "fresh-process")

        with ThreadPoolExecutor(4) as pool:
            return dict(zip(cases, pool.map(once, cases), strict=True))

    first = render_all(list(settings), "1")
    for case, run in first.items():
        knobs = _knobs(run)
        # In Airwindows, knob 0 picks one of many effects, which then renames the others.
        chosen = knobs[:1] if case.effect == AIRWINDOWS else knobs
        if chosen:
            settings[Case(case.effect, f"knobs at {KNOB_RAW}")] = dict.fromkeys(chosen, KNOB_RAW)
    first |= render_all([case for case in settings if case not in first], "1")
    second = render_all(list(settings), "2")
    _report_precision(first, settings)
    echo = _long_echo(source, folder)
    return Setup(source, odd_source, folder, settings, first, second, echo)


def _report_precision(first: dict[Case, Run], settings: dict[Case, dict[int, float]]) -> None:
    rows = []
    for case, asked in settings.items():
        if not asked or _problem(first[case]):
            continue
        (reply,) = first[case].replies
        assert isinstance(reply, Rendered)
        used = {setting.index: setting.raw for setting in reply.settings}
        exact = sum(abs(used.get(index, -1) - raw) < 1e-6 for index, raw in asked.items())
        rows.append({"Effect": case.effect, "Knobs": len(asked), "Exact to 1e-6": exact,
                     "Rounded to a step": len(asked) - exact})
    report("precision", f"Knobs that report back the raw value {KNOB_RAW}", rows)


@pytest.fixture(scope="module")
def summary() -> Iterator[Summary]:
    """One row per effect, reported once every test has filled in its column."""
    rows: Summary = {}
    yield rows
    table = [{"Effect": effect, **columns} for effect, columns in rows.items()]
    report("repeatability", "Is every render identical? If not, the largest difference", table)


def _conclude(mode: str, results: dict[Case, list[str]], summary: Summary) -> None:
    """Add a column to the summary, then fail if a render broke or a listed effect changed."""
    by_effect: dict[str, list[str]] = {}
    for case, cells in results.items():
        by_effect.setdefault(case.effect, []).extend(cells)
    broken = {}
    for effect, cells in by_effect.items():
        levels = [float(cell.split()[0]) for cell in cells if cell.endswith(" dB")]
        problems = [cell for cell in cells if cell != IDENTICAL and not cell.endswith(" dB")]
        worst = f"{max(levels):.1f} dB" if levels else IDENTICAL
        summary.setdefault(effect, {})[mode] = problems[0] if problems else worst
        if problems:
            broken[effect] = problems
    assert not broken, "these renders did not finish"
    assert set(LISTED[mode]) <= set(by_effect), "the list names an effect that does not exist"
    changed = [effect for effect in LISTED[mode] if summary[effect][mode] != IDENTICAL]
    assert not changed, f"listed as repeatable for {mode}, but the bytes changed"


def test_fresh_processes(setup: Setup, summary: Summary) -> None:
    """The same request in two new processes should give the same file."""
    sound = synthetic_sound()
    results = {}
    rows = []
    for case in setup.settings:
        runs = (setup.first[case], setup.second[case])
        problems = [problem for run in runs if (problem := _problem(run))]
        result = problems[0] if problems else _compare(runs[1].replies[0], runs[0].replies[0])
        level = "" if problems else (
            f"{level_db(read_output(setup.output(case, '1')), sound):.1f}"
        )
        results[case] = [result]
        stuck = sum(r.load_attempts - 1 for run in runs for r in run.replies
                    if isinstance(r, Rendered))
        rows.append({"Effect": case.effect, "Settings": case.variant, "Second render": result,
                     "Level next to the input (dB)": level,
                     "Stuck loads": stuck})
    report("fresh-process", "Two renders in fresh processes", rows)
    _conclude("fresh-process", results, summary)


@pytest.mark.parametrize("mode", ["fresh-instance", "reset-instance"])
def test_renders_that_share_a_process(setup: Setup, summary: Summary, mode: str) -> None:
    """An earlier render must not leak into a later one."""

    def sequence(case: Case) -> Run:
        def line(source: Path, step: str) -> str:
            output = setup.output(case, f"{mode}-{step}")
            return request_line(source, output, case.effect, settings=setup.settings[case])

        echo_output = str(setup.output(case, f"{mode}-echo"))
        echo = json.dumps({**json.loads(setup.echo), "output_path": echo_output})
        first, again, after_echo, after_odd = (line(setup.source, step) for step in STEPS)
        odd = line(setup.odd_source, "odd")
        return try_serve([first, again, echo, after_echo, odd, after_odd], mode)

    cases = [case for case in setup.settings if not _problem(setup.first[case])]
    with ThreadPoolExecutor(4) as pool:
        runs = dict(zip(cases, pool.map(sequence, cases), strict=True))
    results = {}
    rows = []
    for case, run in runs.items():
        problem = _problem(run)
        reference = setup.first[case].replies[0]
        # The sequence also holds the echo and the odd length, which are not compared.
        cells = [problem] * len(STEPS) if problem else [
            _compare(run.replies[i], reference) for i in (0, 1, 3, 5)
        ]
        results[case] = cells
        rows.append({"Effect": case.effect, "Settings": case.variant,
                     **dict(zip(STEPS, cells, strict=True)), "Stuck loads": run.stuck_loads})
    report(mode, f"Renders with {mode}, compared with a fresh process", rows)
    _conclude(mode, results, summary)
