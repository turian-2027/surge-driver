"""Can a request pick each choice of the Airwindows knobs that hold a whole number?"""

from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import probe, request_line, serve, synthetic_sound

from surge_driver.audio import Audio
from surge_driver.wire import Failed, Rendered

# The number of the knob and its last choice.
KNOBS = {
    "AD Clip": (4, 2),
    "Buss Colors": (1, 7),
    "De-Bess": (5, 1),
    "Focus": (3, 4),
    "Fracture": (2, 3),
    "Pocket Verbs": (1, 5),
    "Voice Of The Starship": (2, 16),
}


@pytest.fixture(scope="module")
def choices() -> dict[str, float]:
    """The raw value of knob 0 for each inner effect."""
    found: dict[str, float] = probe("--effect", "Airwindows")["inner_effects"]
    return found


@pytest.mark.parametrize("inner", KNOBS)
def test_the_first_and_last_choice_play(
    inner: str,
    choices: dict[str, float],
    make_input: Callable[[str, Audio], Path],
    tmp_path: Path,
) -> None:
    """A choice, by number or by raw value, must not silently play as some other one."""
    source = make_input("sound", synthetic_sound())
    knob, last = KNOBS[inner]
    shown = probe("--effect", "Airwindows", "--set", f"0={choices[inner]}")["settings"]
    others = [s["index"] for s in shown if s["index"] % 5 == 0 and s["index"] not in (0, 5 * knob)]
    settings = {0: choices[inner]} | dict.fromkeys(others, 0.5)

    def line(name: str, index: int, whole: int) -> str:
        output = tmp_path / f"{name}.wav"
        kept = {i: raw for i, raw in settings.items() if i != index}
        whole_numbers = {index: whole}
        return request_line(source, output, "Airwindows", settings=kept, whole=whole_numbers)

    def raw_line(name: str, n: int) -> str:
        place = {5 * knob: 0.005 + 0.99 * n / last}
        output = tmp_path / f"{name}.wav"
        return request_line(source, output, "Airwindows", settings=settings | place)

    first, second, final, above, on_a_float, raw_second, raw_final = serve(
        [
            line("first", 5 * knob, 0),
            line("second", 5 * knob, 1),
            line("last", 5 * knob, last),
            line("above", 5 * knob, last + 1),
            line("float", others[0], 0),
            raw_line("raw_second", 1),
            raw_line("raw_last", last),
        ]
    )
    assert isinstance(first, Rendered), first
    assert isinstance(final, Rendered), final
    texts = [{s.index: s.text for s in reply.settings}[5 * knob] for reply in (first, final)]
    assert texts[0] != texts[1]
    assert first.output_sha256 != final.output_sha256
    assert isinstance(above, Failed)
    assert f"goes up to {last}" in above.error
    assert isinstance(on_a_float, Failed)
    assert "does not hold a whole number" in on_a_float.error
    # The README's formula: a raw value reaches the same choice as its number.
    for by_number, by_raw in ((second, raw_second), (final, raw_final)):
        assert isinstance(by_number, Rendered), by_number
        assert isinstance(by_raw, Rendered), by_raw
        shown = [{s.index: s.text for s in r.settings}[5 * knob] for r in (by_number, by_raw)]
        assert shown[0] == shown[1]


def test_other_effects_take_no_whole_numbers(
    make_input: Callable[[str, Audio], Path], tmp_path: Path
) -> None:
    """Their knobs take raw values only, so a whole number there must not be silently dropped."""
    source = make_input("sound", synthetic_sound())
    (reply,) = serve([request_line(source, tmp_path / "out.wav", "Chorus", whole={5: 0})])
    assert isinstance(reply, Failed)
    assert "takes no whole numbers" in reply.error
