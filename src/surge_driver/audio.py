"""WAV files in, float32 WAV files out."""

import hashlib
import struct
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

Audio = NDArray[np.float32]  # channels first

_CHANNELS = 2
_FRAME_BYTES = 4 * _CHANNELS
_IEEE_FLOAT = 3
_HEADER_BYTES = 58


def read_stereo(path: Path) -> tuple[Audio, int]:
    """Read a WAV file. A mono file goes to both channels unchanged."""
    from pedalboard.io import AudioFile

    if path.suffix.lower() != ".wav":
        raise ValueError(f"input must be a .wav file, got {path.name}")
    with AudioFile(str(path)) as file:
        audio, rate = file.read(file.frames), file.samplerate
    if audio.shape[0] not in (1, _CHANNELS) or audio.shape[1] == 0:
        raise ValueError(f"input must be mono or stereo and not empty, got shape {audio.shape}")
    if not np.isfinite(audio).all():
        raise ValueError("input contains NaN or infinity")
    if rate != int(rate):
        raise ValueError(f"sample rate must be a whole number, got {rate}")
    return np.repeat(audio, _CHANNELS // audio.shape[0], axis=0), int(rate)


def write_stereo(path: Path, audio: Audio, sample_rate_hz: int) -> str:
    """Write a float32 WAV file with a fixed 58-byte header, and return its SHA-256."""
    if audio.shape[0] != _CHANNELS or not np.isfinite(audio).all():
        raise ValueError("output must be stereo and finite")
    frames = audio.shape[1]
    data_bytes = frames * _FRAME_BYTES
    if data_bytes + _HEADER_BYTES >= 2**32:
        raise ValueError("output is too long for a WAV file")
    byte_rate = sample_rate_hz * _FRAME_BYTES
    header = (
        struct.pack("<4sI4s", b"RIFF", _HEADER_BYTES - 8 + data_bytes, b"WAVE")
        + struct.pack("<4sIHH", b"fmt ", 18, _IEEE_FLOAT, _CHANNELS)
        + struct.pack("<IIHHH", sample_rate_hz, byte_rate, _FRAME_BYTES, 32, 0)
        + struct.pack("<4sII4sI", b"fact", 4, frames, b"data", data_bytes)
    )
    content = header + audio.T.astype("<f4").tobytes()
    partial = path.with_name(path.name + ".partial")
    partial.write_bytes(content)
    partial.replace(path)
    return hashlib.sha256(content).hexdigest()
