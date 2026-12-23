"""Command line: probe, render, serve and profile."""

import argparse
import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from surge_driver.renderer import InProcessRenderer, Isolation, answer_in_new_process
from surge_driver.wire import Reply, Setting, parse_setting, to_line

DEFAULT_PLUGIN = Path("/usr/lib/vst3/Surge XT Effects.vst3")
_PROBE_SAMPLE_RATE_HZ = 48_000


def _setting(text: str) -> Setting:
    index, _, raw = text.partition("=")
    return parse_setting(f'{{"index": {index}, "raw": {raw}}}')


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="surge-driver", description=__doc__)
    parser.add_argument("--plugin", type=Path, default=DEFAULT_PLUGIN, help="the VST3 to load")
    commands = parser.add_subparsers(dest="command", required=True)
    probe = commands.add_parser("probe", help="list the effects, or one effect's settings")
    probe.add_argument("--effect", help="an effect name from the list")
    probe.add_argument(
        "--set", type=_setting, action="append", default=[], metavar="INDEX=RAW", dest="settings"
    )
    commands.add_parser("render", help="read one JSON request from stdin and print one reply")
    serve = commands.add_parser("serve", help="answer JSON lines from stdin until it ends")
    serve.add_argument(
        "--isolation", type=Isolation, choices=list(Isolation), default=Isolation.FRESH_PROCESS
    )
    profile = commands.add_parser("profile", help="time requests and the plug-in (Linux)")
    profile.add_argument("--repeats", type=int, default=12, help="samples for each timing")
    return parser.parse_args()


def _probe(arguments: argparse.Namespace, out: TextIO) -> int:
    from surge_driver.engine import AIRWINDOWS, SurgeEffects

    engine = SurgeEffects(arguments.plugin)
    if arguments.effect is None:
        result: dict[str, object] = {"effects": engine.effect_names}
    else:
        engine.load(arguments.effect, tuple(arguments.settings), _PROBE_SAMPLE_RATE_HZ)
        settings = [asdict(setting) for setting in engine.settings()]
        result = {"effect": arguments.effect, "settings": settings}
        if arguments.effect == AIRWINDOWS:
            result["inner_effects"] = engine.airwindows_choices()
    print(json.dumps(result, indent=2, allow_nan=False), file=out)
    return 0


def _render(arguments: argparse.Namespace, out: TextIO) -> int:
    reply = InProcessRenderer(arguments.plugin, reuse_instance=False).answer(sys.stdin.read())
    print(to_line(reply), file=out)
    return 0 if reply.ok else 1


def _serve(arguments: argparse.Namespace, out: TextIO) -> int:
    answer: Callable[[str], Reply]
    if arguments.isolation is Isolation.FRESH_PROCESS:

        def answer(line: str) -> Reply:
            return answer_in_new_process(line, arguments.plugin)
    else:
        reuse = arguments.isolation is Isolation.RESET_INSTANCE
        answer = InProcessRenderer(arguments.plugin, reuse_instance=reuse).answer
    for line in sys.stdin:
        print(to_line(answer(line)), file=out, flush=True)
    return 0


def _profile(arguments: argparse.Namespace, out: TextIO) -> int:
    from surge_driver.profile import run_profile

    print(run_profile(arguments.plugin, arguments.repeats), file=out)
    return 0


def main() -> int:
    """Run one command."""
    arguments = _arguments()
    # A plug-in may print to stdout. Keep the real stdout for replies and send the rest to stderr.
    with os.fdopen(os.dup(1), "w", encoding="utf-8") as out:
        os.dup2(2, 1)
        commands = {"probe": _probe, "render": _render, "serve": _serve, "profile": _profile}
        return commands[arguments.command](arguments, out)
