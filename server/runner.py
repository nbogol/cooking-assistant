"""Runs a list of steps on the oven, one after another, in its own thread.

Only one run exists at a time and it lives in memory: after a restart nothing resumes.
"""

import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from config import ROOT, settings
from oven_control import (
    PROGRAMS,
    READ_ERRORS,
    Cancelled,
    Event,
    Kind,
    NotReady,
    OvenControl,
    OvenError,
    OvenState,
)

log = logging.getLogger(__name__)

# The program this server started, until its end is confirmed. A file, so a crash does not lose it.
STARTED_FILE = ROOT / "server" / ".data" / "started_program.json"

NOT_READY = "The oven must be on, at the main menu, with MobileStart lit."


class BadStep(Exception):
    """Nothing was sent."""


class RunState(StrEnum):
    RUNNING = "running"
    STOPPING = "stopping"
    DONE = "done"
    STOPPED = "stopped"
    FAILED = "failed"


class StepState(StrEnum):
    PENDING = "pending"
    STARTING = "starting"
    HEATING = "heating"
    COOKING = "cooking"
    DONE = "done"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass
class Step:
    program_id: int
    celsius: int
    minutes: int
    state: StepState = StepState.PENDING

    @property
    def name(self) -> str:
        return PROGRAMS[self.program_id]["name"]


# What starts an alert on the page, and what ends it.
ALERTS = {Kind.USER_NEEDED: "attention", Kind.LOST_CONTACT: "danger", Kind.NOT_CONFIRMED_SAFE: "danger"}
CLEARS = {Kind.USER_RESPONDED: Kind.USER_NEEDED, Kind.CONTACT_RESTORED: Kind.LOST_CONTACT}


class Runner:
    def __init__(
        self,
        connect: Callable[[Callable[[Event], None]], OvenControl],
        started_file: Path | None = None,
    ):
        self._connect = connect
        self._started_file = started_file or STARTED_FILE
        self._started: dict | None = self._load_started()
        self._control: OvenControl | None = None
        self._lock = threading.RLock()  # guards everything below; never held while calling Miele
        self._connecting = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._closed = False
        self._steps: list[Step] = []
        self._state: RunState | None = None
        self._message = ""
        self._why = ""  # why it was stopped, if nobody pressed Stop
        self._ended_at = float("-inf")
        self._retried_at = float("-inf")
        self._events: deque[dict] = deque(maxlen=settings.run.history_events)
        self._alerts: dict[Kind, tuple[str, float]] = {}

    @property
    def control(self) -> OvenControl:
        """Connects on first use, so the page works while Miele cannot be reached."""
        with self._connecting:
            if self._control is None:
                self._control = self._connect(self._on_event)
            return self._control

    @property
    def active(self) -> bool:
        return self._state in (RunState.RUNNING, RunState.STOPPING)

    @property
    def running(self) -> bool:
        return self._state == RunState.RUNNING

    def start(self, steps: list[Step]) -> None:
        """Raises BadStep for a wrong step and NotReady if the run cannot start."""
        if not 1 <= len(steps) <= settings.run.max_steps:
            raise BadStep(f"a run has 1 to {settings.run.max_steps} steps")
        for number, step in enumerate(steps, 1):
            try:
                OvenControl.validate(step.program_id, step.celsius, step.minutes * 60)
            except ValueError as error:
                raise BadStep(f"step {number}: {error}") from None
        self._require_free()
        if not self.control.read().ready:
            raise NotReady(NOT_READY)
        with self._lock:
            self._require_free()  # another tab may have been faster
            self._steps = steps
            for number, step in enumerate(steps, 1):
                log.info("run: step %d of %d: %s, %d C, %d min",
                         number, len(steps), step.name, step.celsius, step.minutes)  # fmt: skip
            self._begin(RunState.RUNNING, self._run)

    def stop(self, why: str = "") -> None:
        """Returns at once; the page follows the state until the oven has confirmed."""
        with self._lock:
            if self.active:
                log.info("stop requested")
                self._why = self._why or why
                self._state = RunState.STOPPING
                self._cancel.set()
                return
        state = self.control.read()
        if not state.cooking:
            raise NotReady("The oven is not cooking.")
        with self._lock:
            self._require_free()
            self._steps = []
            self._remember(state.program, state.timer_set)  # now it is ours to end
            log.info("stop requested for a program that this server did not start")
            self._begin(RunState.STOPPING, self._stop_unwatched, why)

    def release(self, why: str) -> None:
        """Nobody watches any more: stop what this server started. Others' programs go on."""
        with self._lock:
            if self.running:
                log.warning("stopping the oven: %s", why)
                self.stop(why)
            if self.active:
                return
            self._retried_at = float("-inf")
        self.end_leftover(why)

    def end_leftover(self, why: str = "its end had not been confirmed") -> None:
        """Stop a program of ours that outlived its run: a failed stop, or a server crash.

        Does nothing without a record of one. Called regularly, because contact may come back.
        """
        now = time.monotonic()
        with self._lock:
            waited = now - self._retried_at >= settings.oven.unsafe_retry_seconds
            if self.active or self._closed or not self._started or not waited:
                return
            self._retried_at = now
        log.warning("checking whether a program started by this server is still on the oven")
        try:
            state = self.control.read()
        except READ_ERRORS:  # the request was logged
            message = "A program started here may still be cooking. Check the oven."
            with self._lock:
                if not self.active:
                    self._alerts.setdefault(Kind.NOT_CONFIRMED_SAFE, (message, now))
            return
        self.saw(state, now)
        with self._lock:
            if self._ours(state) and not self._closed and not self.active:
                log.warning("stopping the oven: %s", why)
                self._steps = []
                self._begin(RunState.STOPPING, self._stop_unwatched, why)

    def started_here(self, state: OvenState) -> bool:
        return self.active or self._ours(state)

    def shutdown(self) -> None:
        """The server is closing: end the run first, or the oven would keep heating."""
        with self._lock:
            self._closed = True
            if self.active:
                log.warning("stopping the oven before closing; please wait")
                self._state = RunState.STOPPING
            self._cancel.set()
            thread = self._thread
        if thread:
            thread.join()

    def saw(self, state: OvenState, read_started: float) -> None:
        """A reading that shows our program is gone ends the alarms raised before it."""
        with self._lock:
            if self.active or read_started <= self._ended_at:
                return
            if state.idle or (self._started and not self._ours(state)):
                self._alerts = {k: v for k, v in self._alerts.items() if v[1] > read_started}
                self._remember(None)

    def snapshot(self) -> dict | None:
        with self._lock:
            if self._state is None:
                return None
            return {
                "state": self._state,
                "message": self._message,
                "steps": [{**asdict(step), "name": step.name} for step in self._steps],
                "seconds_left": self._control.time_left if self._control else None,
                "events": list(self._events),
            }

    def clear(self) -> None:
        """Forget the last run. Alarms stay: they are about the oven, not about the run."""
        with self._lock:
            if self.active:
                raise NotReady("The run is still active.")
            self._state, self._message, self._steps = None, "", []
            self._events.clear()

    def alerts(self) -> list[dict]:
        with self._lock:
            return [{"level": ALERTS[k], "message": v[0]} for k, v in self._alerts.items()]

    # --- In the thread -----------------------------------------------------

    def _run(self) -> None:
        for number, step in enumerate(self._steps, 1):
            step.state = StepState.STARTING
            try:
                if number > 1:
                    self._wait_until_ready()
                log.info("step %d starts: %s", number, step.name)
                self._note("step", f"Step {number}: {step.name}")
                self._remember(step.program_id)  # before it is sent, in case of a crash
                self.control.cook(
                    step.program_id, step.celsius, step.minutes * 60, cancel=self._cancel
                )
            except Cancelled:
                step.state = StepState.STOPPED
                raise
            except BaseException:
                step.state = StepState.FAILED
                raise
            step.state = StepState.DONE
        self._finish(RunState.DONE, "All steps are done. The oven has stopped heating.")

    def _wait_until_ready(self) -> None:
        end = time.monotonic() + settings.run.ready_limit_seconds
        while not self._cancel.is_set():
            try:
                if self.control.read().ready:
                    return
            except READ_ERRORS as error:
                log.warning("status read failed: %s", OvenControl.clean(error))
            if time.monotonic() >= end:
                raise NotReady(f"The oven did not become ready for the next step. {NOT_READY}")
            self._cancel.wait(settings.run.ready_poll_seconds)
        raise Cancelled("stopped between two steps")

    def _stop_unwatched(self) -> None:
        try:
            self.control.stop()
        except (NotReady, *READ_ERRORS) as error:
            log.warning("could not stop it the normal way: %s", OvenControl.clean(error))
            if self._may_be_ours():  # only loaded, or not readable
                self.control.shut_off()  # tries for a while, and raises the alarm if it fails
        self._finish(RunState.STOPPED, self._stopped_message())

    def _may_be_ours(self) -> bool:
        try:
            return self._ours(self.control.read())
        except READ_ERRORS:
            return True

    def _stopped_message(self) -> str:
        return f"Stopped: {self._why}." if self._why else "Stopped."

    # --- Helpers -----------------------------------------------------------

    def _ours(self, state: OvenState) -> bool:
        """The program on the oven is the one this server started, not one started by hand."""
        started = self._started
        return bool(
            started
            and state.program == started["program_id"]
            and (started["timer_set"] or not state.timer_set)
        )

    def _remember(self, program_id: int | None, timer_set: bool = False) -> None:
        started = {"program_id": program_id, "timer_set": timer_set} if program_id else None
        if started == self._started:
            return
        if started:
            self._started_file.parent.mkdir(parents=True, exist_ok=True)
            new_file = self._started_file.with_suffix(".new")
            new_file.write_text(json.dumps(started))
            new_file.replace(self._started_file)
        else:
            self._started_file.unlink(missing_ok=True)
        self._started = started

    def _load_started(self) -> dict | None:
        try:
            saved = json.loads(self._started_file.read_text())
            return {"program_id": int(saved["program_id"]), "timer_set": bool(saved["timer_set"])}
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.warning("cannot read %s: %s", self._started_file.name, error)
            return None

    def _require_free(self) -> None:
        if self._closed:
            raise NotReady("The server is closing.")
        if self.active:
            raise NotReady("A run is already active.")

    def _begin(self, state: RunState, work: Callable[[], None], why: str = "") -> None:
        self._state, self._message, self._why = state, "", why
        self._events.clear()
        self._alerts.clear()
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._guard, args=(work,), name="run")
        self._thread.start()

    def _guard(self, work: Callable[[], None]) -> None:
        try:
            work()
        except Cancelled:
            self._finish(RunState.STOPPED, self._stopped_message())
        except OvenError as error:
            self._finish(RunState.FAILED, f"The run ended: {error}")
        except BaseException as error:
            log.exception("the run failed")
            self._finish(RunState.FAILED, f"The run ended: {OvenControl.clean(error)}", sure=False)

    def _finish(self, state: RunState, message: str, sure: bool = True) -> None:
        """With sure, the oven has confirmed the end unless there is an alarm."""
        with self._lock:
            # Nobody has to come any more. Alarms about a hot oven stay.
            self._alerts.pop(Kind.USER_NEEDED, None)
            if Kind.NOT_CONFIRMED_SAFE in self._alerts:
                state, message = RunState.FAILED, "The oven did not confirm that it stopped."
            self._state, self._message = state, message
            self._ended_at = self._retried_at = time.monotonic()
            if sure and Kind.NOT_CONFIRMED_SAFE not in self._alerts:
                self._remember(None)
            level = logging.WARNING if state == RunState.FAILED else logging.INFO
            log.log(level, "run %s: %s", state, message)
            self._note("end", message)

    def _on_event(self, event: Event) -> None:
        with self._lock:
            if event.kind in ALERTS:
                self._alerts[event.kind] = (event.message, time.monotonic())
            self._alerts.pop(CLEARS.get(event.kind), None)
            current = next((s for s in self._steps if s.state in (
                StepState.STARTING, StepState.HEATING)), None)  # fmt: skip
            if current and event.kind == Kind.HEATING:
                current.state = StepState.HEATING
            elif current and event.kind == Kind.HOT:
                current.state = StepState.COOKING
            self._note(event.kind, event.message)

    def _note(self, kind: str, message: str) -> None:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        self._events.append({"time": now, "kind": kind, "message": message})
