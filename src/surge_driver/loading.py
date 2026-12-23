"""A time limit for loading the plug-in, which can get stuck for good.

Surge XT Effects 1.4.0 has a race in its constructor (`SurgefxAudioProcessor`). It queues an update
for its own message thread before it sets `paramChangeListener`, which that update calls. If the
thread gets there first, it calls an empty function, and the exception ends the thread. Loading
then waits for that thread forever. The driver cannot revive it, so the way on is a new process.
"""

import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager

LOAD_SECONDS = 5.0  # loading normally takes a tenth of a second
STUCK_EXIT_CODE = 75


def _give_up() -> None:
    message = f"surge-driver: the plug-in got stuck while loading; exit code {STUCK_EXIT_CODE}\n"
    sys.stderr.write(message)
    sys.stderr.flush()
    os._exit(STUCK_EXIT_CODE)  # the main thread is stuck inside the plug-in


@contextmanager
def load_deadline() -> Iterator[None]:
    """End the process if the enclosed load does not finish in time."""
    timer = threading.Timer(LOAD_SECONDS, _give_up)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
