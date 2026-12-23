"""Weak settings: what Mix does near zero, and where slow modulation starts."""

from collections.abc import Callable
from functools import cache
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
from conftest import (
    RATE_HZ,
    level_db,
    probe,
    read_output,
    render_all,
    report,
    request_line,
    synthetic_sound,
)

from surge_driver.audio import Audio

MakeInput = Callable[[str, Audio], Path]
EFFECTS = ("Chorus", "Flanger", "Phaser", "Reverb 1", "Reverb 2", "Delay")
MODULATED = ("Chorus", "Flanger", "Phaser")
SETTLED = 2048  # by then a mix has moved from where it starts to its setting
LEAD = 4800
WEAKER_DB = range(0, -41, -5)
WEAK_MIX = 0.01  # -40 dB
STEPS = tuple(10.0**-power for power in range(6, 10))
ONE_HZ = 7 / 16  # raw Rate: from 2**-7 to 2**9 Hz
CYCLE = RATE_HZ
SHIFTS = (0.1, 0.25, 0.5, 1.0)
DEACTIVATED = 4  # added to a knob's index


def _mix(effect: str, amount: float) -> float:
    """Raw value for a mix from 0 to 1. Flanger's knob runs from -100% to 100%."""
    return (1 + amount) / 2 if effect == "Flanger" else amount


@cache
def _knobs(effect: str) -> dict[str, int]:
    shown = probe("--effect", effect)["settings"]
    return {knob["name"]: knob["index"] for knob in shown if knob["index"] % 5 == 0}


def _knob(effect: str, ending: str) -> int:
    (index,) = [index for name, index in _knobs(effect).items() if name.endswith(ending)]
    return index


def _peak_db(sound: Audio, reference: Audio) -> float:
    return float(20 * np.log10(np.abs(sound).max() / np.abs(reference).max() + 1e-15))


def _after_gain(output: Audio, sound: Audio) -> tuple[float, float]:
    """Best single gain in dB, and what it leaves unexplained."""
    wet, dry = output[:, SETTLED:], sound[:, SETTLED:]
    gain = float(np.vdot(wet, dry) / np.vdot(dry, dry))
    return 20 * float(np.log10(gain)), level_db(wet - gain * dry, dry)


def _delay(output: Audio, sound: Audio) -> int:
    """Shift, in samples, at which the output matches the input best."""
    size = 2 * sound.shape[1]
    spectra = np.fft.rfft(output[0], size) * np.conj(np.fft.rfft(sound[0], size))
    peak = int(np.argmax(np.abs(np.fft.irfft(spectra, size))))
    return peak if peak < size // 2 else peak - size


def test_mix_at_zero(make_input: MakeInput, tmp_path: Path) -> None:
    """A mix of zero should return the input: no delay, no level change, no shift in balance."""
    sound = synthetic_sound()
    sources = {
        "sound": sound,
        "late": np.pad(sound, ((0, 0), (LEAD, 0))),
        "mono": np.stack([sound[0], sound[0]]),
        "quiet": np.stack([sound[0], sound[0]]) / 10,
    }
    paths = {name: make_input(f"mix-{name}", audio) for name, audio in sources.items()}
    rows = []
    settled_difference = {}
    for effect in EFFECTS:
        settings = {_knob(effect, "Mix"): _mix(effect, 0)}
        render_all(
            [
                request_line(path, tmp_path / f"{name}.wav", effect, settings=settings)
                for name, path in paths.items()
            ]
        )
        outputs = {name: read_output(tmp_path / f"{name}.wav") for name in paths}

        difference = outputs["sound"] - sound
        settled_difference[effect] = _peak_db(difference[:, SETTLED:], sound)
        late = _peak_db(outputs["late"] - sources["late"], sound)
        gain, unexplained = _after_gain(outputs["mono"], sources["mono"])
        _, quiet_unexplained = _after_gain(outputs["quiet"], sources["quiet"])
        middle, side = (
            _after_gain(*(audio[:1] + sign * audio[1:] for audio in (outputs["sound"], sound)))[0]
            for sign in (1, -1)
        )
        mono = outputs["mono"][:, SETTLED:]
        rows.append(
            {
                "Effect": effect,
                "Largest difference (dB)": f"{_peak_db(difference, sound):.1f}",
                f"After {SETTLED} samples": f"{settled_difference[effect]:.1f}",
                "With 0.1 s of silence first": f"{late:.1f}",
                "Delay (samples)": _delay(outputs["sound"], sound),
                "Level, mono input (dB)": f"{gain:+.3f}",
                "Left against right, mono input (dB)": f"{level_db(mono[:1], mono[1:]):+.3f}",
                "Unexplained by one gain, mono input (dB)": f"{unexplained:.1f}",
                "The same, 20 dB quieter": f"{quiet_unexplained:.1f}",
                "Side against middle, stereo input (dB)": f"{side - middle:+.3f}",
            }
        )
    report("mix-zero", "Mix at 0, everything else at its default: how far from the input?", rows)
    del settled_difference["Flanger"]  # its level changes even at a mix of 0
    assert max(settled_difference.values()) < -120


def test_mix_goes_down_smoothly(make_input: MakeInput, tmp_path: Path) -> None:
    """Each 5 dB less mix should take about 5 dB off the effect."""
    sound = synthetic_sound()
    source = make_input("mix", sound)
    rows, step_rows, falls = [], [], []
    for effect in EFFECTS:
        knob = _knob(effect, "Mix")

        def outputs(raws: list[float], effect: str = effect, knob: int = knob) -> list[Audio]:
            files = [tmp_path / f"{i}.wav" for i in range(len(raws))]
            requests = zip(files, raws, strict=True)
            render_all(
                [request_line(source, file, effect, settings={knob: raw}) for file, raw in requests]
            )
            return [read_output(file)[:, SETTLED:] for file in files]

        amounts = [0.0, *(10 ** (weaker / 20) for weaker in WEAKER_DB)]
        dry, *wet = outputs([_mix(effect, amount) for amount in amounts])
        levels = [level_db(output - dry, sound[:, SETTLED:]) for output in wet]
        falls += [before - after for before, after in pairwise(levels)]
        pairs = zip(WEAKER_DB, levels, strict=True)
        cells = {f"{weaker} dB": f"{level:.1f}" for weaker, level in pairs}
        rows.append({"Effect": effect, **cells})

        weak = [WEAK_MIX, *(WEAK_MIX + step for step in STEPS)]
        base, *moved = outputs([_mix(effect, amount) for amount in weak])
        noticed = [s for s, out in zip(STEPS, moved, strict=True) if not np.array_equal(out, base)]
        step_rows.append(
            {
                "Effect": effect,
                "Smallest step that changes the output": f"{min(noticed):.0e}",
                "As a change of mix (dB)": f"{20 * np.log10(1 + min(noticed) / WEAK_MIX):.6f}",
            }
        )
    title = "Difference from a mix of 0, next to the input (dB), with Mix lowered in dB steps"
    report("mix-steps", title, rows)
    report("mix-smallest", f"Smallest step of Mix, near {WEAK_MIX:.0%}", step_rows)
    assert min(falls) > 4
    assert max(falls) < 6


@pytest.mark.parametrize("stopped", [False, True])
def test_modulation_phase(make_input: MakeInput, tmp_path: Path, *, stopped: bool) -> None:
    """Silence before the sound moves the modulation on, and one full cycle brings it back.

    Phaser can also stand still, with its Rate knob as the phase.
    """
    sound = synthetic_sound(CYCLE // 4)  # a quarter of a cycle

    def late(cycles: float) -> Path:
        frames = round(cycles * CYCLE / 32) * 32
        return make_input(f"late-{cycles}", np.pad(sound, ((0, 0), (frames, 0))))

    start = late(1)
    rows = []
    changes = {}
    for effect in ("Phaser",) if stopped else MODULATED:
        rate, mix, depth = (_knob(effect, ending) for ending in ("Rate", "Mix", "Depth"))
        settings = {mix: 1.0, depth: 0.5, rate: 0.0 if stopped else ONE_HZ}
        if stopped:
            settings[rate + DEACTIVATED] = 1.0
        files = [tmp_path / f"{i}.wav" for i in range(len(SHIFTS) + 1)]
        lines = [request_line(start, files[0], effect, settings=settings)]
        for file, shift in zip(files[1:], SHIFTS, strict=True):
            if stopped:
                lines.append(request_line(start, file, effect, settings=settings | {rate: shift}))
            else:
                lines.append(request_line(late(1 + shift), file, effect, settings=settings))
        reply = render_all(lines)[0]
        (text,) = [setting.text for setting in reply.settings if setting.index == rate]
        first, *shifted = (read_output(file)[:, -sound.shape[1] :] for file in files)
        levels = [level_db(output - first, first) for output in shifted]
        cells = {f"{s:g} cycle": f"{level:.1f}" for s, level in zip(SHIFTS, levels, strict=True)}
        rows.append({"Effect": effect, "Rate shown": text, **cells})
        changes[effect] = levels
    name = "phase-stopped" if stopped else "phase"
    how = "its Rate knob, modulation stopped" if stopped else "silence before the sound"
    report(name, f"Change in the output when the modulation starts later, by {how} (dB)", rows)
    for effect, levels in changes.items():
        assert levels[0] > -40, f"{effect}: a different phase must sound different"
        assert levels[-1] < levels[0] - 15, f"{effect}: a full cycle must bring the phase back"
