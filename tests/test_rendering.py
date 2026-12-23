"""Checks of single renders against known answers. These need the plug-in."""

import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
from conftest import (
    RATE_HZ,
    level_db,
    read_output,
    render,
    report,
    request_line,
    serve,
    synthetic_sound,
)

from surge_driver.audio import Audio
from surge_driver.wire import EffectiveSetting, Failed, Rendered

MakeInput = Callable[[str, Audio], Path]


def index_of(settings: tuple[EffectiveSetting, ...], ending: str) -> int:
    """Find the one knob whose name ends this way."""
    (index,) = [s.index for s in settings if s.index % 5 == 0 and s.name.endswith(ending)]
    return index


def test_neutral_settings_return_the_input(make_input: MakeInput, tmp_path: Path) -> None:
    """An alignment, gain or channel mistake in the driver shows up here first.

    Surge moves Delay's mix a quarter of the way to its setting in each block of 32 samples,
    starting from the default. So at a mix of 0% the start of the file still holds a little wet
    sound, and what follows does not.
    """
    sound = synthetic_sound()
    lead = 4800
    late_sound = np.pad(sound, ((0, 0), (lead, 0)))
    source, late_source = make_input("neutral", sound), make_input("late", late_sound)
    output = tmp_path / "out.wav"

    render(request_line(source, output, "EQ"))
    eq = level_db(read_output(output) - sound, sound)
    names = render(request_line(source, output, "Delay")).settings
    dry = {index_of(names, "Mix"): 0}
    render(request_line(source, output, "Delay", settings=dry))
    difference = read_output(output) - sound
    render(request_line(late_source, output, "Delay", settings=dry))
    late = level_db(read_output(output) - late_sound, late_sound)

    settled = 64 * 32
    levels = {
        "EQ, every gain at 0 dB": eq,
        "Delay, mix at 0%": level_db(difference, sound),
        f"Delay, mix at 0%, after the first {settled} samples": level_db(
            difference[:, settled:], sound[:, settled:]
        ),
        "Delay, mix at 0%, with 0.1 s of silence first": late,
    }
    rows = [{"Case": case, "Difference (dB)": f"{level:.1f}"} for case, level in levels.items()]
    report("neutral", "Difference from the input at neutral settings", rows)
    del levels["Delay, mix at 0%"]
    assert max(levels.values()) < -120


def test_mono_goes_to_both_channels_and_length_is_exact(tmp_path: Path) -> None:
    """A length that is not a multiple of 32 must come back unshifted and uncut, plus the tail."""
    samples = (synthetic_sound(1001)[0] * 32767).astype("<i2")
    with wave.open(str(tmp_path / "mono.wav"), "wb") as file:
        file.setparams((1, 2, RATE_HZ, 0, "NONE", ""))
        file.writeframes(samples.tobytes())
    line = request_line(tmp_path / "mono.wav", tmp_path / "out.wav", "EQ", tail_seconds=0.01)
    assert render(line).frames == 1001 + 480
    output = read_output(tmp_path / "out.wav")
    expected = (samples / 32768).astype(np.float32)
    assert np.array_equal(output[0], output[1])
    assert level_db(output[0, :1001] - expected, expected) < -60


def test_serve_answers_every_line_and_survives_a_bad_one(
    make_input: MakeInput, tmp_path: Path
) -> None:
    """Callers match replies to requests by order, so an error must take its own line."""
    good = request_line(make_input("serve", synthetic_sound(3200)), tmp_path / "out.wav", "EQ")
    missing = request_line(tmp_path / "missing.wav", tmp_path / "out.wav", "EQ")
    for isolation in ("fresh-process", "fresh-instance", "reset-instance"):
        replies = serve([good, "{", missing, good], isolation)
        assert [type(reply) for reply in replies] == [Rendered, Failed, Failed, Rendered]


def rbj_bell_db(frequency: Audio, centre_hz: float, gain_db: float, octaves: float) -> Audio:
    """Gain of the peaking filter in Robert Bristow-Johnson's Audio EQ Cookbook."""
    amplitude = 10 ** (gain_db / 40)
    centre = 2 * np.pi * centre_hz / RATE_HZ
    alpha = np.sin(centre) * np.sinh(np.log(2) / 2 * octaves * centre / np.sin(centre))
    z = np.exp(-2j * np.pi * frequency / RATE_HZ)
    middle = -2 * np.cos(centre) * z
    top = 1 + alpha * amplitude + middle + (1 - alpha * amplitude) * z**2
    bottom = 1 + alpha / amplitude + middle + (1 - alpha / amplitude) * z**2
    result: Audio = 20 * np.log10(np.abs(top / bottom))
    return result


@pytest.mark.parametrize("centre_hz", [1000.0, 10_000.0])
def test_eq_bell_against_the_textbook_bell(
    centre_hz: float, make_input: MakeInput, tmp_path: Path
) -> None:
    """Record how far Surge's bell is from the RBJ bell with the same three numbers."""
    gain_db, octaves = 6.0, 1.0
    impulse = np.zeros((2, 2 * RATE_HZ), np.float32)
    impulse[:, RATE_HZ] = 0.5  # after one second, when the filter has settled
    source = make_input("impulse", impulse)
    names = render(request_line(source, tmp_path / "out.wav", "EQ")).settings
    settings = {  # Surge's ranges: -60 to 70 semitones from 440 Hz, 0 to 5 octaves, +-48 dB
        index_of(names, "Frequency 1"): (12 * np.log2(centre_hz / 440) + 60) / 130,
        index_of(names, "Bandwidth 1"): octaves / 5,
        index_of(names, "Gain 1"): (gain_db + 48) / 96,
    }
    reply = render(request_line(source, tmp_path / "out.wav", "EQ", settings=settings))
    raw = {setting.index: setting.raw for setting in reply.settings}
    assert all(abs(raw[index] - wanted) < 1e-6 for index, wanted in settings.items())

    response = np.fft.rfft(read_output(tmp_path / "out.wav")[0, RATE_HZ:].astype(np.float64) / 0.5)
    surge_db = 20 * np.log10(np.abs(response))  # one bin per hertz
    points = [50, 100, 200, 500, 700, 1000, 1400, 2000, 5000, 7000, 10_000, 14_000, 20_000]
    textbook_db = rbj_bell_db(np.array(points, np.float64), centre_hz, gain_db, octaves)
    rows = [
        {
            "Frequency (Hz)": point,
            "Surge (dB)": round(float(surge_db[point]), 3),
            "RBJ (dB)": round(float(textbook), 3),
            "Difference (dB)": round(float(surge_db[point] - textbook), 3),
        }
        for point, textbook in zip(points, textbook_db, strict=True)
    ]
    shown = ", ".join(setting.text for setting in reply.settings if setting.index in settings)
    title = f"EQ bell against RBJ at {centre_hz:.0f} Hz (Surge shows {shown})"
    report(f"eq-bell-{centre_hz:.0f}", title, rows)
    assert abs(surge_db[int(centre_hz)] - gain_db) < 0.1
