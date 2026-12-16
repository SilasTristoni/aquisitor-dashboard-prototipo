"""Session scheduling for independently polled instruments."""

import asyncio
from time import monotonic


class SessionCadence:
    expected_interval_seconds: float = 1.0
    _interval_changed: asyncio.Event | None = None

    def set_session_interval(self, milliseconds: int) -> None:
        self.expected_interval_seconds = milliseconds / 1000
        if self._interval_changed is not None:
            self._interval_changed.set()

    async def wait_for_next_cycle(self, started: float) -> None:
        if self._interval_changed is None:
            self._interval_changed = asyncio.Event()
        while True:
            self._interval_changed.clear()
            remaining = started + self.expected_interval_seconds - monotonic()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self._interval_changed.wait(), remaining)
            except TimeoutError:
                return
