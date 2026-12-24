"""Runs as a separate program and searches texts with patterns from strangers. A pattern can take longer than
the universe is old, and Python cannot stop it from another thread, so each search has an alarm here."""

import json
import re
import resource
import signal
import sys
import time

SECONDS_PER_SEARCH = 0.5
SECONDS = 30
MEMORY = 400 * 1024 * 1024


class TooSlow(Exception):
    pass


def stop(*_: object) -> None:
    raise TooSlow


def search(pattern: str, text: str) -> bool | None:
    signal.setitimer(signal.ITIMER_REAL, SECONDS_PER_SEARCH)
    try:
        return re.search(pattern, text) is not None
    except (TooSlow, MemoryError, RecursionError):
        return None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def main() -> None:
    signal.signal(signal.SIGALRM, stop)
    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS + 10, SECONDS + 10))
    if sys.platform == "linux":  # macOS does not support this limit.
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    work = json.load(sys.stdin)
    end = time.monotonic() + SECONDS
    found = [
        search(work["patterns"][p], work["texts"][t]) if time.monotonic() < end else None for p, t in work["pairs"]
    ]
    json.dump(found, sys.stdout)


if __name__ == "__main__":
    main()
