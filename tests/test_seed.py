"""A seed decides every random number an effect draws."""

from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import (
    airwindows_settings,
    level_db,
    probe,
    read_output,
    render_all,
    report,
    request_line,
    synthetic_sound,
)

from surge_driver.audio import Audio
from surge_driver.renderer import InProcessRenderer

# One effect for each place that Surge takes a seed from, and each effect known to vary.
RANDOM: dict[str, dict[str, float]] = {
    "Tape": {},
    "Spring Reverb": {},
    "Combulator": {},
    "Floaty Delay": {"Time": 0.3},  # so that its echoes fall inside the file
    "Flanger": {"Waveform": 0.7},  # Sample & Hold
    "Phaser": {"Waveform": 0.9},  # Noise or Sample & Hold
    "Neuron": {"Waveform": 1.0},  # shown as Square, but plays noise
}
GALACTIC = {"Replace": 0.5, "Brightness": 0.5, "Modulation": 0.7, "Size": 0.7, "Mix": 1.0}


def _settings(effect: str, special: dict[str, float]) -> dict[int, float]:
    knobs = [s for s in probe("--effect", effect)["settings"] if s["index"] % 5 == 0]
    return {
        s["index"]: next((raw for name, raw in special.items() if s["name"].endswith(name)), 0.7)
        for s in knobs
    }


def test_a_seed_repeats_every_random_effect(
    tmp_path: Path, make_input: Callable[[str, Audio], Path]
) -> None:
    """The same seed gives the same bytes in new processes, and another seed gives others.

    The second half also shows that the settings here are random at all.
    """
    source = make_input("seeded", synthetic_sound())
    cases = {name: (name, _settings(name, special)) for name, special in RANDOM.items()}
    cases["Galactic"] = ("Airwindows", airwindows_settings("Galactic", GALACTIC))
    seeds = (7, 7, 7, 8)
    lines = [
        request_line(source, tmp_path / f"{name}-{n}.wav", effect, settings=settings, seed=seed)
        for name, (effect, settings) in cases.items()
        for n, seed in enumerate(seeds)
    ]
    replies = render_all(lines)
    rows, wrong = [], []
    for i, name in enumerate(cases):
        group = replies[i * len(seeds) : (i + 1) * len(seeds)]
        shas = [reply.output_sha256 for reply in group]
        first, other = (read_output(Path(group[n].output_path)) for n in (0, 3))
        same, differs = len(set(shas[:3])) == 1, shas[3] != shas[0]
        difference = f"{level_db(other - first, first):.1f} dB"
        rows.append({"Effect": name, "Same seed": same, "Another seed": difference})
        if not (same and differs):
            wrong.append((name, shas))
    report("seed", "Three renders with one seed, and one with another", rows)
    assert not wrong


def test_a_seed_needs_a_fresh_process(tmp_path: Path) -> None:
    """In our own process the seeds are already set, so ignoring the request would mislead."""
    line = request_line(tmp_path / "in.wav", tmp_path / "out.wav", "EQ", seed=1)
    reply = InProcessRenderer(tmp_path / "none.vst3", reuse_instance=False).answer(line)
    assert not reply.ok
    assert "fresh-process" in reply.error


def test_a_seed_that_did_not_load_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux only warns when it cannot preload a library, so the render would be random."""
    monkeypatch.setenv("SURGE_DRIVER_SEED", "1")
    line = request_line(tmp_path / "in.wav", tmp_path / "out.wav", "EQ")
    reply = InProcessRenderer(tmp_path / "none.vst3", reuse_instance=False).answer(line)
    assert not reply.ok
    assert "did not load" in reply.error
