"""Run one real `render` command and record when each stage starts and ends.

`profile` starts this as `python -m surge_driver.stages MARKS PLUGIN`, with the request on stdin.
The marks are monotonic times, which every process on a Linux machine shares.
"""

import time

STARTED = time.monotonic()

import json  # noqa: E402  the clock must be read before the other imports
import sys  # noqa: E402
from collections.abc import Callable  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402


def main() -> int:
    """Wrap the functions that a render calls, then call the normal command line."""
    marks_path, plugin_path = sys.argv[1:]
    import pedalboard.io  # noqa: F401  a render imports this inside `read_stereo`

    from surge_driver import cli, renderer
    from surge_driver.engine import SurgeEffects

    imported = time.monotonic()
    spent: dict[str, float] = {}

    def timed(stage: str, function: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped(*arguments: Any, **options: Any) -> Any:  # noqa: ANN401
            start = time.monotonic()
            result = function(*arguments, **options)
            spent[stage] = time.monotonic() - start
            return result

        return wrapped

    for owner, name, stage in (
        (SurgeEffects, "__init__", "plug-in load"),
        (SurgeEffects, "load", "effect and settings"),
        (SurgeEffects, "render", "render"),
        (renderer, "read_stereo", "read the input file"),
        (renderer, "write_stereo", "write the output file"),
    ):
        setattr(owner, name, timed(stage, getattr(owner, name)))
    sys.argv = ["surge-driver", "--plugin", plugin_path, "render"]
    code = cli.main()
    marks = {"started": STARTED, "imported": imported, "done": time.monotonic(), "spent": spent}
    Path(marks_path).write_text(json.dumps(marks), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
