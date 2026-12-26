"""Give a render process a seed that decides every random number Surge draws."""

import atexit
import os
import subprocess
import tempfile
from functools import cache
from importlib.resources import as_file, files
from pathlib import Path

_SEED = "SURGE_DRIVER_SEED"
_LOADED = "SURGE_DRIVER_SEED_LOADED"  # set by fixed_seeds.c when it starts


@cache
def _library() -> Path:
    """Compile fixed_seeds.c once per process of ours."""
    folder = tempfile.TemporaryDirectory(prefix="surge-driver-")
    atexit.register(folder.cleanup)
    library = Path(folder.name) / "fixed_seeds.so"
    with as_file(files("surge_driver").joinpath("fixed_seeds.c")) as source:
        command = ["cc", "-shared", "-fPIC", "-O1", "-o", str(library), str(source), "-ldl"]
        done = subprocess.run(command, stderr=subprocess.PIPE, text=True, check=False)
    if done.returncode != 0:
        raise OSError(f"a seed needs a C compiler, and cc failed: {done.stderr}")
    return library


def seeded_environment(seed: int | None) -> dict[str, str] | None:
    """The environment for a render process. None keeps ours, and Surge's own random seeds."""
    if seed is None:
        return None
    preload = ":".join(filter(None, (str(_library()), os.environ.get("LD_PRELOAD"))))
    return {**os.environ, "LD_PRELOAD": preload, _SEED: str(seed)}


def check_seed_is_in_use() -> None:
    """Fail if this process was given a seed, but Linux went on without the library."""
    if _SEED in os.environ and _LOADED not in os.environ:
        raise OSError("this process was given a seed, but the library that uses it did not load")
