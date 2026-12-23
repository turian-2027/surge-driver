# surge-driver

surge-driver renders an audio file through one [Surge XT](https://github.com/surge-synthesizer/surge) effect from the command line. It loads the "Surge XT Effects" VST3 plug-in with [pedalboard](https://github.com/spotify/pedalboard). You choose the effect and its raw settings, and get back a float32 WAV file.

This is a first version. The [test workflow](.github/workflows/test.yml) runs it on Ubuntu 24.04 with Surge XT 1.4.0 and prints its measurements in each run's summary.

## Install

You need Linux on x86-64 with glibc 2.35 or later, [uv](https://docs.astral.sh/uv/) and the [Surge XT 1.4.0 `.deb`](https://github.com/surge-synthesizer/surge/releases/tag/v1.4.0). Then, in this folder:

```sh
uv sync --locked
```

If the plug-in does not load on a machine without a display, put `xvfb-run -a` before the command. For a plug-in installed somewhere other than `/usr/lib/vst3`, pass `--plugin PATH` before the command name.

## Use

List the effects, then one effect's settings:

```sh
uv run surge-driver probe
uv run surge-driver probe --effect EQ
uv run surge-driver probe --effect EQ --set 0=0.5625
```

Each setting has an index, a name, a raw value from 0 to 1 and the text Surge shows for it. Indices that are multiples of 5 are knobs. The four after each knob are its on/off switches: tempo sync, extended range, absolute and deactivated. `probe` lists only the ones the effect uses. In Airwindows, knob 0 picks the inner effect and so changes the other names.

Render one file:

```sh
echo '{"input_path": "in.wav", "output_path": "out.wav", "effect": "EQ", "settings": [{"index": 0, "raw": 0.5625}]}' \
  | uv run surge-driver render
```

`serve` takes the same requests, one per line on stdin, and prints one reply line for each, in order. A bad request gets an error reply and does not stop it. It exits when its input ends.

| `serve --isolation` | Each request gets |
| --- | --- |
| `fresh-process` (default) | a new process |
| `fresh-instance` | a new plug-in instance in the same process |
| `reset-instance` | the same instance, with a new effect object, then a reset |

## When the plug-in gets stuck

Surge XT Effects 1.4.0 has a race while it loads: now and then its message thread dies and loading never finishes. [loading.py](src/surge_driver/loading.py) explains it. The driver gives loading 5 seconds, then prints a message to stderr and ends that process with exit code 75.

- With `fresh-process`, `serve` then starts another process, up to three in all. `load_attempts` in the reply says how many it took.
- With the other two, `serve` itself exits with code 75, because the stuck thread cannot be freed. Requests without a reply were not rendered. `reset-instance` loads the plug-in once, while `fresh-instance` runs the risk at every request.
- `render`, `probe` and `profile` also exit with code 75.

A `fresh-process` render is stopped after 600 seconds. The other two have no limit once the plug-in is loaded. If `serve` itself is killed during a `fresh-process` render, that render carries on and may leave a file ending in `.unfinished`.

Each render first deletes any older file at its output path, and the new file gets that name only when the render has succeeded. So a failed render leaves no file there. A line that is not a valid request is refused and deletes nothing. The output path must not be the input file.

## Profile

`profile` takes about a minute and a half and prints one table for each of these, then all of them as JSON:

- whole requests in each `--isolation`, for inputs of 0.75, 1.5, 3 and 12 seconds, and what that means as a fixed cost plus a cost per second
- the rendering time of every effect
- requests per second, with one worker and with one per core
- where a fresh process spends its time
- the plug-in's own steps, and memory growth

If `ffmpeg` is installed, its `equalizer` and `chorus` filters run on the same files for scale, with one `ffmpeg` process per request. More `--repeats` give a steadier 95th percentile. Requests that got stuck and were sent again are counted, and their waiting time is included.

## Wire format

[wire.schema.json](src/surge_driver/wire.schema.json) defines the requests and replies. Unknown keys, repeated keys, NaN and infinity are refused.

## What happens to the audio

- **Mono:** a mono input goes to both channels at full level. The output is always stereo.
- **Length:** the output is as long as the input. An echo or reverb that rings on is cut there, unless the request adds silence with `tail_seconds`.
- **Padding:** Surge works in blocks of 32 samples, so the driver pads the input to a multiple of 32 and trims the output.
- **Clipping:** the plug-in clips its output at ±2.0.
- **Start of the file:** some effects glide to their settings over the first moments. Delay's mix, for example, takes about 0.04 s to settle from its default. If that matters, put 0.1 s of silence at the start of the input.
- **Side chain:** the plug-in's side-chain input is not connected. Vocoder, Ring Modulator and Audio Input can use it.
- **File:** the output has a fixed 58-byte header and no metadata, so equal audio gives equal files.

## Repeatability

The tests render every effect several times and compare the bytes: at its defaults, and with its knobs at 0.7. They use every modulation waveform and every Nimbus mode. **Where an effect has a Mix knob, every test sets it to 100%, so "defaults" there means the defaults with Mix at 100%.** [repeatable_effects.json](tests/repeatable_effects.json) lists the effects and settings that must give the same bytes for each `--isolation`. A listed render must also be audible and differ from the input. **The list covers only the settings tested.**

These settings use random numbers, found by reading the Surge 1.4.0 source:

| Effect | Random when |
| --- | --- |
| Phaser, Flanger | Waveform is Noise or Sample & Hold |
| Neuron | Waveform is Square. Surge's menu is out of step with its generator, so Square plays noise and Noise does not. |
| Floaty Delay | Pitch Depth or Filter Depth is above 0 |
| Combulator | Extra Noise is above 0 |
| Tape | the Depth or Variance of its Degrade section is above 0 |
| Spring Reverb | Chaos is above 0, or Knock is on |
| Nimbus | Granularizer with Density above its centre or any Spread, and parts of Spectral Madness |
| Airwindows | some of its effects |

- **Seeds:** Tape and Spring Reverb take theirs from the system's random device. Phaser, Flanger, Neuron, Floaty Delay and Combulator take theirs from the clock. All seven differ on every render.
- **Nimbus:** its generator always starts the same way, but runs on from one render to the next with `reset-instance`.
- **Airwindows:** it holds many effects, and the two tested ones changed nothing at these settings. It is not on the list.
- **Vocoder and Audio Input:** they read a second input, which this driver cannot supply. Surge never clears that memory, so now and then they play whatever was in it. They are not on the list. Without that input, Vocoder is silent when fully wet.
- **`reset-instance`:** more effects vary, because something from the previous render stays behind.

## Licence

surge-driver is licensed under the [GNU General Public License, version 3](LICENSE). One file, [wire.schema.json](src/surge_driver/wire.schema.json), is licensed under the [Apache License 2.0](LICENSES/Apache-2.0.txt) instead, so that any caller may copy it.
