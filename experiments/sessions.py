"""Load Surge XT Effects sessions saved with old and new wave numbers, and read back the wave."""

import sys
from pathlib import Path

from surge_driver.engine import SurgeEffects
from surge_driver.state import read_state, write_state

engine = SurgeEffects(Path(sys.argv[1]))
engine.load("Neuron", (), 48000)
slot = next(s.index for s in engine.settings() if s.name.endswith("Waveform")) // 5
expected = {
    "2": ["Sine", "Triangle", "Ramp", "Noise", "Sample & Hold", "Square"],  # 1.3.4
    "3": ["Sine", "Triangle", "Ramp", "Saw", "Square", "Noise"],  # 1.4.0 and 1.4.1
}
wrong = 0
for version, names in expected.items():
    for wave, name in enumerate(names):
        preset = engine._plugin.preset_data
        state = read_state(preset)
        state.set("streamingVersion", version)
        state.set(f"surgeval_{slot}", str(wave))
        engine._assign("preset_data", write_state(state, preset))
        engine._play_silence(48000)
        shown = engine._plugin._parameters[slot * 5].string_value
        kept = read_state(engine._plugin.preset_data).get(f"surgeval_{slot}")
        print(f"RESULT session {version}, wave {wave}: value {kept}, shows {shown}, want {name}")
        wrong += shown != name
sys.exit(wrong > 0)
