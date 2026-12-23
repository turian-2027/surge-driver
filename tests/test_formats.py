"""Checks of the wire format, the WAV writer and the plug-in state. None needs the plug-in."""

import json
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from surge_driver.audio import write_stereo
from surge_driver.state import read_state, with_settings, write_state
from surge_driver.wire import RequestError, Setting, WholeNumber, parse_request, to_line

GOOD = '{"input_path": "a.wav", "output_path": "b.wav", "effect": "EQ", "settings": %s%s}'


def test_a_good_request_is_read_in_full() -> None:
    """The tail defaults to none, and raw values keep every digit."""
    request = parse_request(GOOD % ('[{"index": 5, "raw": 0.123456789}]', ""))
    assert request.settings == (Setting(5, 0.123456789),)
    assert request.tail_seconds == 0


def test_a_whole_number_survives_the_trip_to_a_new_process() -> None:
    """The request is written again for each render process, and must stay the same."""
    request = parse_request(GOOD % ('[{"index": 5, "whole": 2}, {"index": 0, "raw": 0.5}]', ""))
    assert request.settings == (WholeNumber(5, 2), Setting(0, 0.5))
    assert parse_request(to_line(request)) == request


@pytest.mark.parametrize(
    ("settings", "more"),
    [
        ('[{"index": 0, "raw": NaN}]', ""),
        ('[{"index": 0, "raw": Infinity}]', ""),
        ('[{"index": 0, "raw": 1e999}]', ""),
        ('[{"index": 0, "raw": 1.01}]', ""),
        ('[{"index": 0, "raw": true}]', ""),
        ('[{"index": 1, "raw": 0.5}]', ""),
        ('[{"index": 60, "raw": 0}]', ""),
        ('[{"index": 5}]', ""),
        ('[{"index": 5, "raw": 0, "whole": 0}]', ""),
        ('[{"index": 5, "whole": 0.5}]', ""),
        ('[{"index": 5, "whole": -1}]', ""),
        ('[{"index": 0, "whole": 1}]', ""),
        ('[{"index": 6, "whole": 1}]', ""),
        ('[{"index": 0, "raw": 0, "name": "x"}]', ""),
        ('[{"index": 0, "raw": 0}, {"index": 0, "raw": 1}]', ""),
        ("[]", ', "tail_seconds": -1'),
        ("[]", ', "tail_seconds": 1e999'),
        ("[]", ', "unknown": 1'),
        ("[]", ', "effect": "Delay"'),
        ("[]", "}"),
    ],
)
def test_a_bad_request_is_refused(settings: str, more: str) -> None:
    """A mistyped request must never render something the caller did not ask for."""
    with pytest.raises(RequestError):
        parse_request(GOOD % (settings, more))


def test_wav_bytes_depend_only_on_the_audio(tmp_path: Path) -> None:
    """Callers compare files by hash, so the header must hold nothing else."""
    audio = np.array([[0.5, -1.5], [0.25, 0.0]], np.float32)
    write_stereo(tmp_path / "a.wav", audio, 44_100)
    content = (tmp_path / "a.wav").read_bytes()
    assert len(content) == 58 + 16
    assert struct.unpack("<4sI", content[:8]) == (b"RIFF", len(content) - 8)
    assert struct.unpack("<HHIIHHH", content[20:38]) == (3, 2, 44_100, 352_800, 8, 32, 0)
    assert struct.unpack("<4sII4sI", content[38:58]) == (b"fact", 4, 2, b"data", 16)
    assert struct.unpack("<4f", content[58:]) == (0.5, 0.25, -1.5, 0.0)


def test_plugin_state_survives_a_round_trip() -> None:
    """Changing one setting must leave the class ID and every other setting alone."""
    state = ET.Element("surgefx", {"fxt": "6", "fxp_0": "0.5", "fxp_1": "0.25", "surgeval_0": "3"})
    state.set("fxp_param_features_1", "8")
    original = b"VST3" + struct.pack("<i", 1) + b"0123456789ABCDEF" * 2 + struct.pack("<q", 48)
    changed = with_settings(state, [Setting(0, 0.1234567891), Setting(6, 1), Setting(9, 0)])
    preset = write_state(changed, original)
    assert preset[8:40] == original[8:40]
    assert read_state(preset).attrib == {
        "fxt": "6",
        "fxp_0": "0.1234567891",
        "fxp_1": "0.25",
        "fxp_param_features_1": "1",
    }


def test_the_schema_file_says_it_is_apache_licensed() -> None:
    """Callers may copy this one file, so its licence has to travel inside it."""
    schema = Path(__file__).parent.parent / "src/surge_driver/wire.schema.json"
    assert "Apache-2.0" in json.loads(schema.read_text(encoding="utf-8"))["$comment"]
