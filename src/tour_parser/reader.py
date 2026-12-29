"""Reads prices in the background, so that the page can show how it is going."""

import asyncio
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx

from tour_parser.client import new_http
from tour_parser.models import OPERATORS, Operator, Trip
from tour_parser.store import Store
from tour_parser.sync import Report, sync
from tour_parser.watch import Schedule, update

log = logging.getLogger(__name__)


class Reader:
    """One search at a time: two at once would double the requests to an operator."""

    def __init__(self, database: Path, http: Callable[[], httpx.AsyncClient] = new_http) -> None:
        self._database = database
        self._http = http
        self._worker = ThreadPoolExecutor(1)
        self._reports: dict[Trip, dict[str, Report]] = {}
        self._waiting: set[Trip] = set()
        self._days_read: dict[str, int] = {}
        self._current: Trip | None = None
        self._cancel: Callable[[], object] | None = None
        self._starting = threading.Lock()

    def start(self, trip: Trip, *, only_missing: bool = False) -> None:
        """Reads all operators, or only those that failed to answer a moment ago."""
        # The button of the page and the schedule of the watches may start one trip at once.
        with self._starting:
            if trip in self._waiting:
                return
            kept: dict[str, Report] = {}
            if only_missing:
                known = self._reports.get(trip, {})
                kept = {slug: report for slug, report in known.items() if report.problem is None}
                if len(kept) == len(known):
                    return
            self._waiting.add(trip)
            self._reports[trip] = kept
        operators = [operator for operator in OPERATORS if operator.slug not in kept]
        self._worker.submit(self._read, trip, operators)

    def is_reading(self, trip: Trip) -> bool:
        return trip in self._waiting

    def read_watched(self, schedule: Schedule) -> Trip | None:
        """Starts the next watched search that is due, unless another search is being read."""
        if self._waiting:
            return None
        now = datetime.now(UTC)
        with closing(Store(self._database)) as store:
            trip = schedule.next(store.watches(), store.searches(now), now)
        if trip:
            self.start(trip)
        return trip

    def answers(self, trip: Trip) -> list[tuple[str, str]]:
        """What each operator has answered; empty when the search was not made in this run."""
        if trip not in self._reports:
            return []
        return [(operator.name, self._answer(trip, operator)) for operator in OPERATORS]

    def _answer(self, trip: Trip, operator: Operator) -> str:
        if report := self._reports[trip].get(operator.slug):
            return outcome(report)
        if trip not in self._waiting:
            return "не получилось"
        if trip != self._current:
            return "ждёт своей очереди"
        return f"читаю, дней: {self._days_read.get(operator.slug, 0)} из {trip.days}"

    def stop(self) -> None:
        self._worker.shutdown(wait=False, cancel_futures=True)
        if self._cancel:
            self._cancel()

    def _read(self, trip: Trip, operators: list[Operator]) -> None:
        def done(report: Report) -> None:
            self._reports[trip][report.operator.slug] = report

        def day_read(operator: Operator, days: int) -> None:
            self._days_read[operator.slug] = days

        async def run(store: Store) -> None:
            task, loop = asyncio.current_task(), asyncio.get_running_loop()
            assert task is not None
            self._cancel = lambda: loop.call_soon_threadsafe(task.cancel)
            try:
                async with self._http() as http:
                    await sync(
                        store,
                        http,
                        trip,
                        max_pages=1,
                        done=done,
                        operators=operators,
                        day_read=day_read,
                    )
                    await update(store, http, datetime.now(UTC))
            finally:
                self._cancel = None

        self._days_read.clear()
        self._current = trip
        try:
            with closing(Store(self._database)) as store:
                asyncio.run(run(store))
        except Exception:
            log.exception("reading %s failed", trip)
        finally:
            self._waiting.discard(trip)


def outcome(report: Report) -> str:
    if report.saved is None:
        return report.problem or report.note
    parts = [f"вариантов: {report.found}"]
    if report.saved.changed:
        parts.append(f"изменилась цена: {report.saved.changed}")
    if report.saved.gone:
        parts.append(f"больше не продаётся: {report.saved.gone}")
    if report.note:
        parts.append(report.note)
    return ", ".join(parts)
