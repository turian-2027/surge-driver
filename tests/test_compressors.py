"""Do Logical and Pressure, two compressors inside Airwindows, turn loud sound down?"""

from collections.abc import Callable
from pathlib import Path

import numpy as np
from conftest import (
    COMPRESSORS,
    RATE_HZ,
    airwindows_settings,
    probe,
    read_output,
    report,
    request_line,
    serve,
)

from surge_driver.audio import Audio
from surge_driver.wire import Rendered

LEVELS_DB = (-40, -30, -20, -10, -6, -40)  # peak level of each second of a 1 kHz tone
LOUD, QUIET_AFTER = 4, 5
TONE_HZ = 1000
WINDOW = RATE_HZ // 100  # 10 ms, a whole number of cycles
MODERATE = {
    "Logical": {"Ratio": 0.4472},  # Surge shows 4:1
    "Pressure": {"Amount": 0.4, "Output": 0.62},
}
# The same compressors with nothing to do, to show that the gain comes from the compression.
IDLE = {"Logical": {"Ratio": 0.0}, "Pressure": {"Amount": 0.0, "Output": 1.0}}


def _tone() -> Audio:
    peaks = np.repeat([10 ** (level / 20) for level in LEVELS_DB], RATE_HZ)
    tone = peaks * np.sin(2 * np.pi * TONE_HZ * np.arange(len(peaks)) / RATE_HZ)
    sound: Audio = np.stack([tone, tone]).astype(np.float32)
    return sound


def _peak_db(sound: Audio) -> float:
    """Level of the 1 kHz tone alone, without the distortion."""
    turns = np.exp(-2j * np.pi * TONE_HZ * np.arange(sound.shape[1]) / RATE_HZ)
    return float(20 * np.log10(2 * abs(np.mean(sound[0] * turns)) + 1e-12))


def _distortion_percent(sound: Audio) -> float:
    power = 2 * float(np.mean(np.square(sound[0], dtype=np.float64)))
    fundamental = 10 ** (_peak_db(sound) / 10)
    return float(100 * np.sqrt(max(power - fundamental, 0) / fundamental))


def _recovery_ms(output: Audio) -> int:
    """How long the gain takes, after the loud part, to come back to within 1 dB."""
    after = output[:, QUIET_AFTER * RATE_HZ :]
    levels = [_peak_db(after[:, i : i + WINDOW]) for i in range(0, RATE_HZ, WINDOW)]
    away = [i for i, level in enumerate(levels) if abs(level - levels[-1]) > 1]
    return 10 * (away[-1] + 1) if away else 0


def test_compressors(make_input: Callable[[str, Audio], Path], tmp_path: Path) -> None:
    """Loud passages must come out clearly quieter, and the same in every fresh start."""
    source = make_input("levels", _tone())
    rows, knob_rows, loud_gains, idle_gains = [], [], {}, {}
    for inner, knobs in COMPRESSORS.items():
        changes = {"compressing": {}, "moderate": MODERATE[inner], "idle": IDLE[inner]}
        for name, change in changes.items():
            settings = airwindows_settings(inner, knobs | change)
            lines = [
                request_line(source, tmp_path / f"{i}.wav", "Airwindows", settings=settings)
                for i in range(2)
            ]
            if name == "compressing":
                replies = serve(lines, "fresh-process") + serve(lines, "fresh-instance")
            else:
                replies = serve(lines[:1])
            assert all(isinstance(reply, Rendered) for reply in replies), replies
            hashes = {reply.output_sha256 for reply in replies if isinstance(reply, Rendered)}
            assert len(hashes) == 1, f"{inner}, {name}: the renders differ"
            output = read_output(tmp_path / "0.wav")
            ends = [output[:, (i + 1) * RATE_HZ - RATE_HZ // 2 : (i + 1) * RATE_HZ]
                    for i in range(len(LEVELS_DB))]
            gains = [_peak_db(end) - level for end, level in zip(ends, LEVELS_DB, strict=True)]
            row = {"Effect": inner, "Setting": name}
            for level, gain in zip(LEVELS_DB[:-1], gains[:-1], strict=True):
                row[f"Gain at {level} dB"] = f"{gain:.1f}"
            row["Distortion at -6 dB (%)"] = f"{_distortion_percent(ends[LOUD]):.1f}"
            row["Recovery (ms)"] = str(_recovery_ms(output))
            rows.append(row)
            if name == "compressing":
                loud_gains[inner] = gains[LOUD] - gains[0]
            elif name == "idle":
                idle_gains[inner] = max(abs(gain) for gain in gains)
        choice = settings[0]
        low, high = (
            probe("--effect", "Airwindows", "--set", f"0={choice}",
                  *(part for index in settings if index for part in ("--set", f"{index}={raw}")))
            for raw in (0, 1)
        )
        knob_rows += [
            {"Effect": inner, "Knob": at_0["name"], "Index": at_0["index"],
             "Raw 0": at_0["text"], "Raw 1": at_1["text"]}
            for at_0, at_1 in zip(low["settings"], high["settings"], strict=True)
            if at_0["index"] % 5 == 0 and at_0["index"] > 0
        ]
    report("compressors", "Gain of a 1 kHz tone at each input level, after half a second", rows)
    report("compressor-knobs", "Knobs of the two compressors", knob_rows)
    assert max(loud_gains.values()) < -6, "the loud part must drop next to the quiet part"
    assert max(idle_gains.values()) < 1, "with nothing to do, the level must stay"
