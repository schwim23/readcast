"""A single background thread that works through the queue in the SQLite table.

One worker is right for one person on one box: Piper is CPU-bound, and the
queue is rarely more than a few links deep. New saves wake it immediately.
"""

from __future__ import annotations

import logging
import threading

from .pipeline import Deps, process

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, deps: Deps, poll_seconds: float = 5.0):
        self.deps = deps
        self.poll_seconds = poll_seconds
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        n = self.deps.db.requeue_stale()
        if n:
            log.info("requeued %d unfinished article(s) from a previous run", n)
        self._thread = threading.Thread(target=self._run, name="readcast-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def notify(self) -> None:
        self._wake.set()

    def run_once(self) -> bool:
        """Process one queued article. Returns False when the queue is empty."""
        row = self.deps.db.claim_next()
        if row is None:
            return False
        process(row, self.deps)
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                while not self._stop.is_set() and self.run_once():
                    pass
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
            self._wake.wait(self.poll_seconds)
            self._wake.clear()
