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

Each setting has an index, a name, a raw value from 0 to 1 and the text Surge shows for it. Indices that are multiples of 5 are knobs. The four after each knob are its on/off switches: tempo sync, extended range, absolute and deactivated. `probe` lists only the ones the effect uses. In Airwindows, knob 0 picks the inner effect and so changes the other names. `probe --effect Airwindows` lists every inner effect with the raw value that picks it. **Set all of its knobs:** any you leave out do not get that inner effect's own defaults.

Seven inner effects have one knob that holds a whole number. A raw value of `0.005 + 0.99 * n / last` picks its choice `n`, counting from 0 to `last`. `last` is 2 for AD Clip, 7 for Buss Colors, 1 for De-Bess, 4 for Focus, 3 for Fracture, 5 for Pocket Verbs and 16 for Voice Of The Starship.

Render one file:

```sh
echo '{"input_path": "in.wav", "output_path": "out.wav", "effect": "EQ", "settings": [{"index": 0, "raw": 0.5625}]}' \
  | uv run surge-driver render
```

Some effects draw random numbers and differ on every render. Add `"seed": 7` to a request to choose those numbers: the same seed gives the same file, and another seed gives another draw. A seed needs a C compiler (`cc`) and `serve` with its default `fresh-process`, or with `copy`. Everything else refuses it.

`serve` takes the same requests, one per line on stdin, and prints one reply line for each, in order. A bad request gets an error reply and does not stop it. It exits when its input ends.

| `serve --isolation` | Each request gets |
| --- | --- |
| `fresh-process` (default) | a new process |
| `copy` | a copy of one process that has made the plug-in and played nothing |
| `fresh-instance` | a new plug-in instance in the same process |
| `reset-instance` | the same instance, with a new effect object, then a reset |

**`copy` gives the same bytes as `fresh-process`, and saves most of the time.** Starting Python and making the plug-in take most of a request, and `copy` does both only once. Each copy plays one file and ends, so nothing of one request can reach the next. [copies.c](src/surge_driver/copies.c) explains what a copy needs to be like a fresh process, and [test_copies.py](tests/test_copies.py) compares the bytes for every effect. It needs a C compiler, too.

## When the plug-in gets stuck

Surge XT Effects 1.4.0 has a race while it loads: now and then its message thread dies and loading never finishes. [loading.py](src/surge_driver/loading.py) explains it. The driver gives loading 5 seconds, then prints a message to stderr and ends that process with exit code 75.

- With `fresh-process`, `serve` then starts another process, up to three in all. `load_attempts` in the reply says how many it took. `copy` does the same when it makes the plug-in, before its first copy.
- With the other two, `serve` itself exits with code 75, because the stuck thread cannot be freed. Requests without a reply were not rendered. `reset-instance` loads the plug-in once, while `fresh-instance` runs the risk at every request.
- `render`, `probe` and `profile` also exit with code 75.

A `fresh-process` render is stopped after 600 seconds, and a `copy` after 60. The reply is then an error that says so. The other two have no limit once the plug-in is loaded. If `serve` itself is killed during a `fresh-process` or `copy` render, that render carries on, up to its limit, and may leave a file ending in `.unfinished`.

Each render first deletes any older file at its output path, and the new file gets that name only when the render has succeeded. So a failed render leaves no file there. A line that is not a valid request is refused and deletes nothing. The output path must not be the input file.

## Profile

`profile` takes about a minute and a half and prints one table for each of these, then all of them as JSON:

- whole requests in each `--isolation`, for inputs of 0.75, 1.5, 3 and 12 seconds
- the rendering time of every effect except Vocoder, which is silent here
- requests per second, with one worker and with one per core
- where a fresh process spends its time
- memory growth

If `ffmpeg` is installed, its `equalizer` and `chorus` filters run on the same files for scale, with one `ffmpeg` process per request. More `--repeats` give a steadier 95th percentile. Each table says how many loads got stuck and whether that time is included.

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

## Weak settings

[test_mix.py](tests/test_mix.py) measures these with everything but Mix at its default.

- **Mix at 0:** Chorus, Phaser, Reverb 1, Reverb 2 and Delay return the input, with no delay and no change of level or balance. Phaser, Reverb 1 and Delay start wetter and glide to 0 over the first moments, so put 0.1 s of silence first.
- **Flanger is different.** Its Mix runs from -100% to 100%, so 0 is a raw value of 0.5. Even there it lowers the level by 4 dB, narrows the stereo image by 9.5 dB and bends loud peaks slightly. Compare a weak Flanger with its own output at a mix of 0, not with the input.
- **Going weaker:** in all six, 5 dB less Mix takes 5 dB off the effect, down to -40 dB. Flanger's steps are a little smaller at first, and grow from 4.2 to 5.0 dB. Mix is a float, so its smallest step is far finer than any audible change.

## Where modulation starts

**Every render of Chorus, Flanger or Phaser in a fresh process or instance begins at the same point of its modulation cycle.** At a slow rate, a short sound hears only the first part of the cycle, and always the same part.

- **To start elsewhere, put silence before the sound.** At 1 Hz, 0.25 s of silence moves the start on by a quarter of a cycle. No knob sets the starting phase.
- **Flanger** by default (Count 4, Spacing 0) spreads four delays evenly over the cycle, so a shift of a quarter or a half sounds the same. Smaller shifts do not.
- **Phaser** can also stand still: switch its Rate off (the fourth index after the knob) and the Rate knob becomes the phase. Its Depth is 0 by default, which means no modulation at all.

## Compressors

Airwindows holds several compressors. Two are tested here, Logical and Pressure: [test_compressors.py](tests/test_compressors.py) measures them with a tone. Neither has a knee control. Logical has no release control, and Pressure has one Reaction Speed for attack and release together. Logical's Threshold and Ratio are not the usual ones: at 4:1 and -20 dB, a steady tone at -6 dB comes out 55 dB quieter. At 16:1 it also raises quiet sound: a tone at -40 dB comes out 12 dB louder, with Makeup Gain at 0 dB.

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
| Airwindows | 27 of its 77 inner effects, among them Galactic and MatrixVerb |

- **To repeat them,** put a `seed` in the request. The driver then loads [fixed_seeds.c](src/surge_driver/fixed_seeds.c) before Surge, which replaces the three sources below.
- **Seeds:** Tape and Spring Reverb take theirs from the system's random device. Phaser, Flanger, Neuron, Floaty Delay and Combulator take theirs from the clock. All seven differ on every render.
- **Nimbus:** its generator always starts the same way, but runs on from one render to the next with `reset-instance`.
- **Airwindows:** its effects start from `rand()`. The VST3 SDK, in both pedalboard and Surge, seeds that from a memory address each time it makes an ID on Linux, so they differ in every process. It holds many effects. Only two are tested and on the list, the compressors Logical and Pressure, each at one setting.
- **Vocoder and Audio Input:** they read a second input, which this driver cannot supply. Surge never clears that memory, so now and then they play whatever was in it. They are not on the list. Without that input, Vocoder is silent when fully wet.
- **`reset-instance`:** more effects vary, because something from the previous render stays behind.

## Licence

surge-driver is licensed under the [GNU General Public License, version 3](LICENSE). One file, [wire.schema.json](src/surge_driver/wire.schema.json), is licensed under the [Apache License 2.0](LICENSES/Apache-2.0.txt) instead, so that any caller may copy it.
