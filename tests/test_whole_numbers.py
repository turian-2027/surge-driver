"""Does the README's raw value pick each choice of the Airwindows knobs that hold a whole number?"""

from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import probe, request_line, serve, synthetic_sound

from surge_driver.audio import Audio
from surge_driver.wire import Rendered

# The number of the knob, and the names Surge shows for its choices 0 to `last`.
KNOBS = {
    "AD Clip": (4, ["Normal", "Gain Matched", "Clipped Only"]),
    "Buss Colors": (1, ["Dark", "Rock", "Lush", "Vibe", "Holo", "Punch", "Steel", "Tube"]),
    "De-Bess": (5, ["Normal", "Esses Only"]),
    "Focus": (3, ["Density", "Drive", "Spiral", "Mojo", "Dyno"]),
    "Fracture": (2, ["1x", "2x", "3x", "4x"]),
    "Pocket Verbs": (1, ["Chamber", "Spring", "Tiled", "Room", "Stretch", "Zarathustra"]),
    # Choices 8 and 9 show the same name.
    "Voice Of The Starship": (
        2,
        [f"Type {n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 9, 10, 11, 12, 13, 14, 15, 16)],
    ),
}


@pytest.fixture(scope="module")
def choices() -> dict[str, float]:
    """The raw value of knob 0 for each inner effect."""
    found: dict[str, float] = probe("--effect", "Airwindows")["inner_effects"]
    return found


@pytest.mark.parametrize("inner", KNOBS)
def test_a_raw_value_picks_each_choice(
    inner: str,
    choices: dict[str, float],
    make_input: Callable[[str, Audio], Path],
    tmp_path: Path,
) -> None:
    """The README gives this formula, and a wrong one would render another choice with no error."""
    source = make_input("sound", synthetic_sound())
    knob, names = KNOBS[inner]
    shown = probe("--effect", "Airwindows", "--set", f"0={choices[inner]}")["settings"]
    knobs = [s["index"] for s in shown if s["index"] % 5 == 0 and s["index"] != 0]
    settings = {0: choices[inner]} | dict.fromkeys(knobs, 0.5)
    last = len(names) - 1
    replies = serve(
        [
            request_line(
                source,
                tmp_path / f"{n}.wav",
                "Airwindows",
                settings=settings | {5 * knob: 0.005 + 0.99 * n / last},
            )
            for n in range(len(names))
        ]
    )
    rendered = [reply for reply in replies if isinstance(reply, Rendered)]
    assert len(rendered) == len(names), replies
    assert [{s.index: s.text for s in r.settings}[5 * knob] for r in rendered] == names
    assert len({r.output_sha256 for r in rendered}) == len(names)
