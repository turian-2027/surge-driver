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

## Which renders repeat

`make test` renders every effect at its defaults, and again with every knob at 0.7, and compares the bytes. [repeatable_effects.json](tests/repeatable_effects.json) lists the effects that must not change; any other difference is only reported.

- Flanger, Combulator, Tape and Spring Reverb give a different file each time at 0.7, even in fresh processes. They repeat at their defaults.
- Vocoder and Audio Input read a second input that this driver cannot supply. Surge never clears that memory, so now and then they play whatever was in it. Without it, Vocoder at its defaults is silent.
- With `reset-instance`, more effects vary, because a reset does not clear everything the previous render left behind.
- Airwindows is a collection, and only two of its effects are tested.

## Profile

`profile` times loading, resetting and rendering, and measures memory growth.

## Wire format

[wire.schema.json](src/surge_driver/wire.schema.json) defines the requests and replies. Unknown keys, repeated keys, NaN and infinity are refused.

## What happens to the audio

- **Mono:** a mono input goes to both channels at full level. The output is always stereo.
- **Length:** the output is as long as the input. An echo or reverb that rings on is cut there, unless the request adds silence with `tail_seconds`.
- **Padding:** Surge works in blocks of 32 samples, so the driver pads the input to a multiple of 32 and trims the output.
- **Clipping:** the plug-in clips its output at ±2.0.
- **Start of the file:** some effects glide to their settings over the first moments. Delay's mix, for example, takes about 0.04 s to settle from its default. If that matters, put 0.1 s of silence at the start of the input.
- **Side chain:** the plug-in's side-chain input is not connected. The Vocoder and the Ring Modulator can use it.
- **File:** the output has a fixed 58-byte header and no metadata, so equal audio gives equal files.

## Repeatability

Some effects draw random numbers, which Surge seeds from the clock, so two renders can differ. The tests render every effect several times, at its defaults and with its knobs moved, and report which ones give the same bytes. Airwindows holds many effects, and the tests try only two of them.

## Licence

surge-driver is licensed under the [GNU General Public License, version 3](LICENSE). One file, [wire.schema.json](src/surge_driver/wire.schema.json), is licensed under the [Apache License 2.0](LICENSES/Apache-2.0.txt) instead, so that any caller may copy it.
