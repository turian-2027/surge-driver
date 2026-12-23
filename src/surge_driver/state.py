"""Read and write the plug-in's saved state.

pedalboard gives the state as a VST3 preset file. Its component chunk holds the XML that Surge XT
Effects saves, in JUCE's binary framing: a magic number, the text's length, the text, a zero byte.
The XML is the one route that sets the effect type and every setting at once, as decimal text.
"""

import struct
import xml.etree.ElementTree as ET
from collections.abc import Iterable

from surge_driver.wire import Setting

_JUCE_XML_MAGIC = 0x21324356
_PRESET_HEADER = "<4si32sq"
_CHUNK_ENTRY = "<4sqq"
PARAMETERS_PER_KNOB = 5  # the knob, then tempo sync, extended, absolute and deactivated


def read_state(preset: bytes) -> ET.Element:
    """Take Surge's XML out of a VST3 preset."""
    magic, _, _, list_offset = struct.unpack_from(_PRESET_HEADER, preset)
    list_id, count = struct.unpack_from("<4si", preset, list_offset)
    if (magic, list_id) != (b"VST3", b"List"):
        raise RuntimeError("the plug-in returned something other than a VST3 preset")
    size = struct.calcsize(_CHUNK_ENTRY)
    entries = [
        struct.unpack_from(_CHUNK_ENTRY, preset, list_offset + 8 + size * i) for i in range(count)
    ]
    offset = next(start for chunk, start, _ in entries if chunk == b"Comp")
    xml_magic, length = struct.unpack_from("<II", preset, offset)
    if xml_magic != _JUCE_XML_MAGIC:
        raise RuntimeError("the plug-in's state is not JUCE XML")
    return ET.fromstring(preset[offset + 8 : offset + 8 + length].decode("utf-8"))


def write_state(state: ET.Element, original: bytes) -> bytes:
    """Wrap Surge's XML in a VST3 preset for the same plug-in as `original`."""
    text = ET.tostring(state, encoding="unicode").encode("utf-8")
    component = struct.pack("<II", _JUCE_XML_MAGIC, len(text)) + text + b"\0"
    start = struct.calcsize(_PRESET_HEADER)
    header = struct.pack(_PRESET_HEADER, b"VST3", 1, original[8:40], start + len(component))
    chunk_list = struct.pack("<4si", b"List", 1)
    entry = struct.pack(_CHUNK_ENTRY, b"Comp", start, len(component))
    return header + component + chunk_list + entry


def with_settings(state: ET.Element, settings: Iterable[Setting]) -> ET.Element:
    """Return a copy of the state with some settings changed."""
    changed = ET.Element(state.tag, state.attrib)
    for setting in settings:
        slot, kind = divmod(setting.index, PARAMETERS_PER_KNOB)
        if kind == 0:
            changed.set(f"fxp_{slot}", repr(setting.raw))
            # Without its saved whole number, a stepped setting is read from the raw value.
            changed.attrib.pop(f"surgeval_{slot}", None)
        else:
            key, bit = f"fxp_param_features_{slot}", 1 << (kind - 1)
            others = int(changed.get(key, "0")) & ~bit
            changed.set(key, str(others | (bit if setting.raw else 0)))
    return changed
