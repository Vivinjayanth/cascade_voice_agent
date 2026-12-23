"""Starts the program again when its code has changed, but never during a call."""
import asyncio
import os
import time

from call_log import HERE

STARTED = time.time()
LIVE: set = set()  # calls going on
RESTART = 3  # the exit code that makes the .bat file start it again


async def reload_when_changed() -> None:
    """New code is never left waiting behind an old window: between calls, a changed file restarts the server."""
    def files():  # listed each time: switching a git branch takes files away and brings others
        found = [f for f in HERE.glob("*.py") if not f.name.startswith("test_")] + [HERE / "medicines.json", HERE / "script.txt", HERE / "telemer_script.json"] + sorted((HERE / "languages").glob("*.json"))
        return [(f.name, f.stat().st_mtime) for f in found]

    was = files()
    while True:
        await asyncio.sleep(2)
        try:
            changed = files() != was
        except OSError:
            continue  # being replaced at this moment
        if not LIVE and changed:
            print("The code has changed: starting again.")
            await asyncio.sleep(1)
            os._exit(RESTART)
