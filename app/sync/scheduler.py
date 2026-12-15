from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

log = logging.getLogger(__name__)


async def run_periodically(
    name: str, interval_s: Callable[[], float], job: Callable[[], object]
) -> None:
    """Run a blocking job now and then every interval_s() seconds, forever, off the event
    loop. The interval is read each time, so a change in Settings applies after the next run.
    """
    while True:
        try:
            await asyncio.to_thread(job)
        except Exception:
            log.exception("%s job crashed", name)
        await asyncio.sleep(interval_s())
