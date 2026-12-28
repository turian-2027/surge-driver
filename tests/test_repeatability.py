"""Which effects give the same bytes every time, and from which starting point.

`repeatable_effects.json` lists the effects and settings we rely on. Anything else that varies is
only reported. A listed render must also be heard: neither silent nor the same as the input.
"""

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import (
    COMPRESSORS,
    Run,
    airwindows_settings,
    level_db,
    probe,
    read_output,
    render,
    report,
    request_line,
    serve,
    synthetic_sound,
    try_serve,
)

from surge_driver.audio import Audio
from surge_driver.engine import AIRWINDOWS, BLOCK_FRAMES
from surge_driver.wire import Rendered, Reply

LISTED: dict[str, dict[str, list[str]]] = json.loads(
    Path(__file__).with_name("repeatable_effects.json").read_text(encoding="utf-8")
)
STEPS = ("First", "Again", "After a long echo", "After an odd length")
KNOB_RAW = 0.7  # wakes noise and modulation that the defaults leave off
IDENTICAL = "identical"
UNHEARD_DB = -60

SETTLED_FRAMES = 2048  # by then a mix has moved from its default to its setting

# These keep the effect audible in one second. Delays are short, and Nimbus plays recent sound:
# far back in its buffer, or frozen from the start, there is only silence.
SPECIAL_KNOBS = {
    "Delay": {"Left": 0.3, "Right": 0.3},
    "Floaty Delay": {"Time": 0.3},
    "Frequency Shifter": {"Time": 0.3},
    "Nimbus": {"Freeze": 0.0, "Position": 0.0},
}
# Choices that decide whether random numbers are used, with the names the plug-in shows.
CHOICES = {
    "Phaser": (
        "Waveform",
        ("Sine", "Triangle", "Ramp", "Saw", "Square", "Noise", "Sample & Hold"),
    ),
    "Flanger": (
        "Waveform",
        ("Sine", "Triangle", "Sawtooth", "Noise", "Sample & Hold", "Square"),
    ),
    "Neuron": (
        "Waveform",
        ("Sine", "Triangle", "Sawtooth", "Noise", "Sample & Hold", "Square"),
    ),
    "Nimbus": ("Mode", ("Granularizer", "Pitch Shifter", "Looping Delay", "Spectral Madness")),
}

class Case(NamedTuple):
    """One effect at one group of settings."""

    effect: str
    variant: str


Summary = dict[Case, dict[str, str]]


class Setup(NamedTuple):
    """Two fresh-process renders of every case, which everything else is compared with."""

    source: Path
    odd_source: Path
    folder: Path
    knobs: dict[str, dict[str, int]]
    settings: dict[Case, dict[int, float]]
    first: dict[Case, Run]
    second: dict[Case, Run]
    echo: str

    def output(self, case: Case, attempt: str) -> Path:
        """Where one render of a case goes."""
        return _output(self.folder, case, attempt)


def _output(folder: Path, case: Case, attempt: str) -> Path:
    return folder / f"{case.effect}-{case.variant}-{attempt}.wav".replace(" ", "_").replace(":", "")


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


def _read_knobs(source: Path, folder: Path) -> dict[str, dict[str, int]]:
    """Return every effect's knobs by name, read through one instance."""
    effects = probe()["effects"]
    lines = [request_line(source, folder / "knobs.wav", effect) for effect in effects]
    replies = [reply for reply in serve(lines, "reset-instance") if isinstance(reply, Rendered)]
    return {
        reply.effect: {s.name: s.index for s in reply.settings if s.index % 5 == 0}
        for reply in replies
    }


def _find(knobs: dict[str, int], ending: str) -> int:
    (index,) = [index for name, index in knobs.items() if name.endswith(ending)]
    return index


def _variants(effect: str, knobs: dict[str, int]) -> dict[str, dict[int, float]]:
    """Return the groups of settings to test. Nothing of the input is mixed back in."""
    if effect == AIRWINDOWS:  # knob 0 picks one of many effects, which then renames the others
        return {
            f"{inner}, compressing": airwindows_settings(inner, values)
            for inner, values in COMPRESSORS.items()
        }
    wet = {index: 1.0 for name, index in knobs.items() if name.endswith("Mix")}
    special = {_find(knobs, ending): raw for ending, raw in SPECIAL_KNOBS.get(effect, {}).items()}
    moved = dict.fromkeys(knobs.values(), KNOB_RAW) | special | wet
    defaults = "defaults, Mix at 100%" if wet else "defaults"
    if effect not in CHOICES:
        return {defaults: wet, f"knobs at {KNOB_RAW}": moved}
    ending, names = CHOICES[effect]
    knob = _find(knobs, ending)
    return {defaults: wet} | {
        f"{ending}: {name}": moved | {knob: position / (len(names) - 1)}
        for position, name in enumerate(names)
    }


def _settings(knobs: dict[str, dict[str, int]]) -> dict[Case, dict[int, float]]:
    return {
        Case(effect, variant): values
        for effect, names in knobs.items()
        for variant, values in _variants(effect, names).items()
    }


def cases_of_every_effect(source: Path, folder: Path) -> dict[Case, dict[int, float]]:
    """Return the settings of every case, for other tests."""
    return _settings(_read_knobs(source, folder))


def _long_echo(source: Path, folder: Path, knobs: dict[str, int]) -> str:
    output = folder / "echo.wav"
    feedback, mix = _find(knobs, "Feedback"), _find(knobs, "Mix")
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
    knobs = _read_knobs(source, folder)
    settings = _settings(knobs)

    def render_all(attempt: str) -> dict[Case, Run]:
        def once(case: Case) -> Run:
            output = _output(folder, case, attempt)
            line = request_line(source, output, case.effect, settings=settings[case])
            return try_serve([line], "fresh-process")

        with ThreadPoolExecutor(4) as pool:
            return dict(zip(settings, pool.map(once, settings), strict=True))

    first = render_all("1")
    second = render_all("2")
    _report_precision(first, settings)
    echo = _long_echo(source, folder, knobs["Delay"])
    return Setup(source, odd_source, folder, knobs, settings, first, second, echo)


def _report_precision(first: dict[Case, Run], settings: dict[Case, dict[int, float]]) -> None:
    rows: dict[str, dict[str, str | int]] = {}
    for case, values in settings.items():
        asked = [index for index, raw in values.items() if raw == KNOB_RAW]
        if not asked or _problem(first[case]):
            continue
        (reply,) = first[case].replies
        assert isinstance(reply, Rendered)
        used = {setting.index: setting.raw for setting in reply.settings}
        exact = sum(abs(used.get(index, -1) - KNOB_RAW) < 1e-6 for index in asked)
        row: dict[str, str | int] = {
            "Effect": case.effect,
            "Knobs": len(asked),
            "Exact to 1e-6": exact,
            "Rounded to a step": len(asked) - exact,
        }
        rows.setdefault(case.effect, row)
    report("precision", f"Knobs that report back the raw value {KNOB_RAW}", list(rows.values()))


@pytest.fixture(scope="module")
def summary() -> Iterator[Summary]:
    """One row per case, reported once every test has filled in its column."""
    rows: Summary = {}
    yield rows
    table = [
        {"Effect": case.effect, "Settings": case.variant, **columns}
        for case, columns in rows.items()
    ]
    report("repeatability", "Is every render identical? If not, the largest difference", table)


def _conclude(mode: str, results: dict[Case, list[str]], summary: Summary) -> None:
    """Add a column to the summary, then fail if a render broke or a listed one changed."""
    broken = {}
    for case, cells in results.items():
        levels = [float(cell.split()[0]) for cell in cells if cell.endswith(" dB")]
        problems = [cell for cell in cells if cell != IDENTICAL and not cell.endswith(" dB")]
        worst = f"{max(levels):.1f} dB" if levels else IDENTICAL
        summary.setdefault(case, {})[mode] = problems[0] if problems else worst
        if problems:
            broken[case] = problems
    assert not broken, "these renders did not finish"
    listed = [Case(effect, variant) for effect, names in LISTED[mode].items() for variant in names]
    unknown = [case for case in listed if case not in results]
    assert not unknown, "the list names something that is not tested"
    changed = [case for case in listed if summary[case][mode] != IDENTICAL]
    assert not changed, f"listed as repeatable for {mode}, but the bytes changed"
    unheard = [case for case in listed if summary[case].get("Heard") == "no"]
    assert not unheard, "listed, but the effect was not heard"


def test_fresh_processes(setup: Setup, summary: Summary) -> None:
    """The same request in two new processes should give the same file."""
    sound = synthetic_sound()[:, SETTLED_FRAMES:]
    results = {}
    rows = []
    for case in setup.settings:
        runs = (setup.first[case], setup.second[case])
        problems = [problem for run in runs if (problem := _problem(run))]
        if problems:
            results[case] = problems
            continue
        results[case] = [_compare(runs[1].replies[0], runs[0].replies[0])]
        output = read_output(setup.output(case, "1"))[:, SETTLED_FRAMES:]
        level, change = level_db(output, sound), level_db(output - sound, sound)
        summary[case] = {"Heard": "yes" if min(level, change) > UNHEARD_DB else "no"}
        stuck = sum(
            reply.load_attempts - 1
            for run in runs
            for reply in run.replies
            if isinstance(reply, Rendered)
        )
        rows.append(
            {
                "Effect": case.effect,
                "Settings": case.variant,
                "Level (dB)": f"{level:.1f}",
                "Change (dB)": f"{change:.1f}",
                "Stuck loads": stuck,
            }
        )
    report("heard", f"Level and change next to the input, after {SETTLED_FRAMES} samples", rows)
    _conclude("fresh-process", results, summary)


@pytest.mark.parametrize("effect", CHOICES)
def test_every_choice_is_heard(setup: Setup, effect: str) -> None:
    """Each choice must be the one the plug-in names, and must sound different from the others."""
    ending, names = CHOICES[effect]
    outputs = set()
    for name in names:
        case = Case(effect, f"{ending}: {name}")
        (reply,) = setup.first[case].replies
        assert isinstance(reply, Rendered)
        shown = {setting.index: setting.text for setting in reply.settings}
        assert shown[_find(setup.knobs[effect], ending)] == name
        outputs.add(setup.output(case, "1").read_bytes())
    assert len(outputs) == len(names), "two choices gave the same sound"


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
