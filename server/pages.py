"""Knows which pages are enabled, and stops the oven when the last one is gone.

An enabled page keeps one connection open. The oven's own timer is not set, so nothing may cook
without a page. Programs started by hand at the oven are left alone. Timers in a page are no use for this: browsers slow them down in hidden tabs.
"""

import logging
import threading
import time

from config import settings
from runner import Runner

log = logging.getLogger(__name__)
CHECK_SECONDS = 0.5


class Pages:
    def __init__(self, runner: Runner):
        self._runner = runner
        self._lock = threading.Lock()  # never held while calling Miele
        self._count = 0
        self._lost_at: float | None = None
        self._closing = threading.Event()
        self._thread = threading.Thread(target=self._watch, name="pages", daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def connected(self) -> bool:
        return self._count > 0

    def connect(self) -> None:
        with self._lock:
            self._count += 1
            self._lost_at = None
            log.info("a page was enabled; %d connected", self._count)

    def disconnect(self) -> None:
        with self._lock:
            self._count -= 1
            if not self._count:
                self._lost_at = time.monotonic()
            log.info("a page was disabled or closed; %d connected", self._count)

    def disable(self) -> None:
        """Someone pressed Disable: do not wait. The page disconnects after this."""
        self._runner.release("polling was disabled")

    def close(self) -> None:
        """The server is closing."""
        self._closing.set()
        if self._thread.is_alive():
            self._thread.join()
        self._runner.release("the server was closed")

    def _watch(self) -> None:
        while not self._closing.wait(CHECK_SECONDS):
            try:
                self._check()
                self._runner.end_leftover()
            except Exception:  # this thread must live as long as the server
                log.exception("the check for connected pages failed")

    def _check(self) -> None:
        with self._lock:
            waited = time.monotonic() - (self._lost_at or float("-inf"))
            alone = not self._count and waited >= settings.web.page_lost_seconds
        # Checked every time: a run may have started while the page was going away.
        if alone and self._runner.running:
            self._runner.release("no enabled page was connected")
