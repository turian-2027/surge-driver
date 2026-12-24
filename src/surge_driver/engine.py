"""One loaded instance of Surge XT Effects."""

import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from pedalboard import VST3Plugin
from pedalboard_native import ExternalPluginReloadType

from surge_driver.audio import Audio
from surge_driver.loading import load_deadline
from surge_driver.state import PARAMETERS_PER_KNOB, read_state, with_settings, write_state
from surge_driver.wire import Change, EffectiveSetting, RequestError, Setting, WholeNumber

BLOCK_FRAMES = 32  # Surge's own block. Any other length adds 32 samples of latency for good.
_BUFFER_FRAMES = 16 * BLOCK_FRAMES
_SETTING_COUNT = 60
_TYPE_INDEX = 60
_TYPE_COUNT = 31  # the last one, Convolution, is a placeholder that the plug-in refuses to load
_INITIAL_EFFECT = "Delay"
AIRWINDOWS = "Airwindows"
_UNUSED = "-"
_WAIT_SECONDS = 10.0
_NAME_STEPS = 2000  # many more than Airwindows has inner effects
_WHOLE_NUMBER = "0"  # how the saved state marks a setting that holds one


class PluginError(RuntimeError):
    """The plug-in did not behave the way this driver needs."""


class SurgeEffects:
    """Loads effects into one plug-in instance and renders through it.

    A new effect object is made for every `load`, even when the effect type stays the same.
    """

    def __init__(self, plugin_path: Path) -> None:
        with load_deadline():
            self._plugin = VST3Plugin(str(plugin_path))
        # pedalboard guesses this from random noise, so fix it to keep every run the same.
        self._assign("_reload_type", ExternalPluginReloadType.ClearsAudioOnReset)
        effect_type = self._plugin._parameters[_TYPE_INDEX]
        steps = range(_TYPE_COUNT)
        names = [effect_type.get_text_for_raw_value(i / (_TYPE_COUNT - 1)) for i in steps]
        if effect_type.name != "FX Type" or names[0] != _INITIAL_EFFECT:
            raise PluginError("this is not the Surge XT Effects version the driver was written for")
        self.effect_names = tuple(names[:-1])
        self.plugin_version = self._plugin.version
        self._defaults = {_INITIAL_EFFECT: read_state(self._plugin.preset_data)}

    def load(self, effect: str, settings: tuple[Change, ...], sample_rate_hz: int) -> None:
        """Make a new effect object with these settings."""
        if effect not in self.effect_names:
            raise RequestError(f"unknown effect {effect!r}; `probe` lists the names")
        self._play_silence(sample_rate_hz)  # the effect must be made at the right sample rate
        if effect not in self._defaults:
            self._defaults[effect] = self._read_defaults(effect, sample_rate_hz)
        chosen = [setting for setting in settings if isinstance(setting, WholeNumber)]
        if chosen and effect != AIRWINDOWS:
            raise RequestError(f"{effect} takes no whole numbers, only Airwindows does")
        # A choice's place on the knob depends on the last choice, which only the made inner effect
        # tells. So the knob starts at 0 and is turned afterwards.
        raws = [s if isinstance(s, Setting) else Setting(s.index, 0.0) for s in settings]
        state = with_settings(self._defaults[effect], raws)
        self._assign("preset_data", write_state(state, self._plugin.preset_data))
        if effect == AIRWINDOWS:
            self._finish_airwindows(sample_rate_hz)
        names = self._names()
        unused = [setting.index for setting in settings if names[setting.index] == _UNUSED]
        if unused:
            raise RequestError(f"{effect} has no setting at index {unused}")
        if chosen:
            self._choose(chosen, sample_rate_hz)

    def settings(self) -> tuple[EffectiveSetting, ...]:
        """Every setting the loaded effect uses."""
        parameters = self._plugin._parameters[:_SETTING_COUNT]
        return tuple(
            EffectiveSetting(index, parameter.name, parameter.raw_value, parameter.string_value)
            for index, parameter in enumerate(parameters)
            if parameter.name != _UNUSED
        )

    def airwindows_choices(self) -> dict[str, float]:
        """Every inner effect by name, with a raw value of knob 0 that picks it.

        Airwindows must be loaded.
        """
        found: dict[str, list[float]] = {}
        for step in range(_NAME_STEPS + 1):
            raw = step / _NAME_STEPS
            name = self._plugin._parameters[0].get_text_for_raw_value(raw)
            found.setdefault(name, []).append(raw)
        return {name: raws[len(raws) // 2] for name, raws in found.items()}

    def render(self, audio: Audio, sample_rate_hz: int) -> Audio:
        """Reset the effect and play stereo audio through it. The length stays the same."""
        frames = audio.shape[1]
        padded = np.pad(audio, ((0, 0), (0, -frames % BLOCK_FRAMES)))
        output: Audio = self._plugin.process(padded, sample_rate_hz, _BUFFER_FRAMES, reset=True)
        if self._plugin.reported_latency_samples != 0 or output.shape != padded.shape:
            raise PluginError("the plug-in added latency")
        trimmed: Audio = output[:, :frames]
        return trimmed

    def reset(self) -> None:
        """Reset the loaded effect without replacing it."""
        self._plugin.reset()

    def _assign(self, name: str, value: object) -> None:
        """Set a plug-in attribute without pedalboard's own `__setattr__`.

        That one first samples 1,000 texts per setting, and moves some settings as it does so.
        """
        object.__setattr__(self._plugin, name, value)

    def _names(self) -> tuple[str, ...]:
        return tuple(parameter.name for parameter in self._plugin._parameters[:_SETTING_COUNT])

    def _play_silence(self, sample_rate_hz: int) -> None:
        silence = np.zeros((2, BLOCK_FRAMES), np.float32)
        self._plugin.process(silence, sample_rate_hz, BLOCK_FRAMES, reset=False)

    def _read_defaults(self, effect: str, sample_rate_hz: int) -> ET.Element:
        """Switch type the way a host does, which is the only way to get an effect's defaults."""
        before = self._names()
        type_index = self.effect_names.index(effect)
        self._plugin._parameters[_TYPE_INDEX].raw_value = type_index / (_TYPE_COUNT - 1)
        self._play_silence(sample_rate_hz)
        self._wait_for_new_names(before)
        return read_state(self._plugin.preset_data)

    def _finish_airwindows(self, sample_rate_hz: int) -> None:
        """Let Airwindows make its inner effect now.

        It does so in its first block. The plug-in then refreshes its settings on another thread,
        and any block played during the refresh passes through dry.
        """
        before = self._names()
        self._play_silence(sample_rate_hz)
        self._play_silence(sample_rate_hz)
        self._wait_for_new_names(before)

    def _choose(self, chosen: list[WholeNumber], sample_rate_hz: int) -> None:
        """Turn the whole-number knobs to the chosen numbers, and check that Surge holds them.

        This plays two blocks of silence that a raw value does not need, so the render starts later.
        """
        slots = {setting: setting.index // PARAMETERS_PER_KNOB for setting in chosen}
        state = read_state(self._plugin.preset_data)
        for setting, slot in slots.items():
            if state.get(f"surgevaltype_{slot}") != _WHOLE_NUMBER:
                raise RequestError(f"index {setting.index} does not hold a whole number")
        # The top of the knob picks its last choice. The texts cannot be counted instead: two of
        # Voice Of The Starship's choices show the same one.
        held = self._turn({setting.index: 1.0 for setting in slots}, sample_rate_hz)
        raws: dict[int, float] = {}
        for setting, slot in slots.items():
            last = int(held.attrib[f"surgeval_{slot}"])
            if setting.whole > last:
                raise RequestError(f"index {setting.index} goes up to {last}")
            # Surge's own place for a choice on a knob: Parameter::intScaledToFloat.
            raws[setting.index] = 0.005 + 0.99 * setting.whole / last
        held = self._turn(raws, sample_rate_hz)
        for setting, slot in slots.items():
            number = held.get(f"surgeval_{slot}")
            if number != str(setting.whole):
                raise PluginError(f"index {setting.index} holds {number}, not {setting.whole}")

    def _turn(self, raws: dict[int, float], sample_rate_hz: int) -> ET.Element:
        """Turn knobs of the loaded effect, and read the state that Surge then holds."""
        for index, raw in raws.items():
            self._plugin._parameters[index].raw_value = raw
        self._play_silence(sample_rate_hz)  # Surge takes the values over when it plays a block
        return read_state(self._plugin.preset_data)

    def _wait_for_new_names(self, before: tuple[str, ...]) -> None:
        """Wait for the plug-in's own message thread, whose last step is to rename the settings."""
        deadline = time.monotonic() + _WAIT_SECONDS
        previous = before
        while time.monotonic() < deadline:
            time.sleep(0.01)
            names = self._names()
            if names != before and names == previous:
                return
            previous = names
        raise PluginError("the plug-in did not change effect in time; try it under xvfb-run")
