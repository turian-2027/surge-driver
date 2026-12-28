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
def _compiled(name: str) -> Path:
    """Compile one of our C files, once per process of ours."""
    folder = tempfile.TemporaryDirectory(prefix="surge-driver-")
    atexit.register(folder.cleanup)
    library = Path(folder.name) / f"{name}.so"
    with as_file(files("surge_driver")) as here:
        source = here / f"{name}.c"
        command = ["cc", "-shared", "-fPIC", "-O1", "-o", str(library), str(source), "-ldl"]
        done = subprocess.run(command, stderr=subprocess.PIPE, text=True, check=False)
    if done.returncode != 0:
        raise OSError(f"a seed needs a C compiler, and cc failed: {done.stderr}")
    return library


def seeded_environment(seed: int | None, *, copies: bool = False) -> dict[str, str]:
    """The environment for a render process. None keeps Surge's own random seeds.

    A process that makes copies of itself also needs copies.c.
    """
    # numpy starts a thread for every core. They spin while they wait, and we use none of them.
    environment = {**os.environ, "OPENBLAS_NUM_THREADS": "1"}
    if seed is None:
        return environment
    names = ("copies", "fixed_seeds") if copies else ("fixed_seeds",)
    preload = [str(_compiled(name)) for name in names]
    if already := os.environ.get("LD_PRELOAD"):
        preload.append(already)
    return {**environment, "LD_PRELOAD": ":".join(preload), _SEED: str(seed)}


def check_seed_is_in_use() -> None:
    """Fail if this process was given a seed, but Linux went on without the library."""
    if _SEED in os.environ and _LOADED not in os.environ:
        raise OSError("this process was given a seed, but the library that uses it did not load")
