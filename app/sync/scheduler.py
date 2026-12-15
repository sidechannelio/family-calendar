from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

log = logging.getLogger(__name__)


async def run_periodically(name: str, interval_s: float, job: Callable[[], object]) -> None:
    """Run a blocking job now and then every interval_s, forever, off the event loop."""
    while True:
        try:
            await asyncio.to_thread(job)
        except Exception:
            log.exception("%s job crashed", name)
        await asyncio.sleep(interval_s)
