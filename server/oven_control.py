"""Control library for the Miele DGC 7440. The future app talks to the oven only through this.

    def tell_user(event):            # the app decides how: push message, sound, screen
        print(event.kind, event.message)

    oven = OvenControl.connect(tell_user)
    oven.cook(program_id=72, celsius=70, seconds=3600)

cook() blocks until the stage has ended, so the app should run it in a worker thread.
Setting the event passed as cancel, from any other thread, ends the stage at once.

When the oven waits for someone, the user is told once and has USER_WAIT_SECONDS to
respond at the oven. After that the oven is shut off.

How the oven works is described in docs/oven-behavior.md.
"""

import http.client
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import miele_api as miele
from config import settings

log = logging.getLogger(__name__)

USER_WAIT_SECONDS = settings.oven.user_wait_seconds
POLL_SECONDS = settings.oven.poll_seconds
CONFIRM_POLL_SECONDS = settings.oven.confirm_poll_seconds
LOAD_LIMIT_SECONDS = settings.oven.load_limit_seconds
START_LIMIT_SECONDS = settings.oven.start_limit_seconds
PREHEAT_LIMIT_SECONDS = settings.oven.preheat_limit_seconds
STOP_LIMIT_SECONDS = settings.oven.stop_limit_seconds
STEAM_REDUCTION_LIMIT_SECONDS = settings.oven.steam_reduction_limit_seconds
SHUT_OFF_LIMIT_SECONDS = settings.oven.shut_off_limit_seconds
LOST_CONTACT_SECONDS = settings.oven.lost_contact_seconds

OFF, ON, RUNNING, PAUSED, ENDED = 1, 2, 5, 6, 7
NOT_CONNECTED = 255  # from Miele's documentation; not seen on this oven
START, STOP = 1, 2
CLEANING_PROGRAM = 334

CAPABILITIES_FILE = Path(__file__).parent / "capabilities" / "dgc7440.json"
_capabilities = json.loads(CAPABILITIES_FILE.read_text())
PROGRAMS: dict[int, dict] = {p["program_id"]: p for p in _capabilities["programs"]}
FAIL_TO_START: list[int] = _capabilities["fail_to_start"]
READ_ERRORS = (miele.ApiError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError)
# The API never sends the text on the display. These were read out by the user.
KNOWN_MESSAGES = {72: "It asks to place the rack on level 2."}


class Kind(StrEnum):
    USER_NEEDED = "user_needed"  # someone must go to the oven
    USER_RESPONDED = "user_responded"  # clear the alert
    USER_TIMEOUT = "user_timeout"  # nobody came; shutting the oven off
    HEATING = "heating"
    HOT = "hot"  # the stage timer starts
    STAGE_DONE = "stage_done"
    SHUT_OFF = "shut_off"  # result of a shut off; the message says what was confirmed
    LOST_CONTACT = "lost_contact"  # alarm: the oven keeps heating without us
    CONTACT_RESTORED = "contact_restored"
    NOT_CONFIRMED_SAFE = "not_confirmed_safe"  # alarm: turn the oven off by hand


@dataclass(frozen=True)
class Event:
    kind: Kind
    message: str


@dataclass(frozen=True)
class OvenState:
    status: int
    program: int
    phase: str
    celsius: float | None
    target: float | None
    wants_attention: bool  # signalInfo
    mobile_start: bool
    actions: tuple[int, ...]  # process actions on offer; read only when they matter
    status_name: str = ""
    program_name: str = ""
    door_open: bool | None = None
    light_on: bool | None = None
    timer_set: bool = False  # the oven's own timer; this app never sets it
    raw: dict = field(default_factory=dict)  # everything, as Miele sent it

    @property
    def ready(self) -> bool:
        """A stage can be started."""
        return self.status == ON and not self.program and self.mobile_start

    @property
    def cooking(self) -> bool:
        return self.status in (RUNNING, PAUSED) and self.program not in (0, CLEANING_PROGRAM)

    @property
    def idle(self) -> bool:
        return self.status in (OFF, ON) and not self.program

    @property
    def quiet(self) -> bool:
        """Nothing goes on that is worth watching."""
        return self.idle or self.status in (ENDED, NOT_CONNECTED)

    @property
    def loaded_not_started(self) -> bool:
        """The state in which the display waits for OK, e.g. Sous-vide's rack message."""
        return (
            self.status == ON
            and self.program not in (0, CLEANING_PROGRAM)
            and not self.actions
        )

    @property
    def waits_for_user(self) -> bool:
        return self.program != CLEANING_PROGRAM and (
            self.wants_attention or self.loaded_not_started
        )

    @property
    def rinsing(self) -> bool:
        return self.program == CLEANING_PROGRAM


class OvenError(Exception):
    """The stage did not complete. The oven has been stopped, or an alarm was raised."""


class NotReady(OvenError):
    """Nothing was sent."""


class Refused(OvenError):
    pass


class ChangedAtOven(OvenError):
    """Someone cancelled or changed the program at the oven."""


class UserTimeout(OvenError):
    pass


class Cancelled(OvenError):
    pass


class OvenControl:
    def __init__(
        self,
        device_id: str,
        notify: Callable[[Event], None],
        user_wait_seconds: float = USER_WAIT_SECONDS,
        ident: dict | None = None,
    ):
        self.device_id = device_id
        self.ident = ident or {}  # model, serial number, software; read once
        self.user_wait_seconds = user_wait_seconds
        self._notify = notify
        self._busy = threading.Lock()
        self._cancel = threading.Event()
        self._time_left: tuple[float, float, bool] | None = None
        self._logged: tuple | None = None
        self._reset()

    @classmethod
    def connect(cls, notify: Callable[[Event], None], **options) -> "OvenControl":
        device_id, ident = miele.find_oven()
        return cls(device_id, notify, ident=ident, **options)

    # --- For the app -------------------------------------------------------

    def read(self) -> OvenState:
        state = self._api("GET", self._path("state?language=en"))
        status, program = state["status"]["value_raw"], state["ProgramID"]["value_raw"] or 0
        actions = ()
        if status == ON and program:
            actions = tuple(self._api("GET", self._path("actions"))["processAction"])
        result = OvenState(
            status=status,
            program=program,
            phase=state["programPhase"]["value_localized"] or "",
            celsius=self._celsius(state.get("temperature")),
            target=self._celsius(state.get("targetTemperature")),
            wants_attention=bool(state["signalInfo"]),
            mobile_start=bool(state["remoteEnable"]["mobileStart"]),
            actions=actions,
            status_name=state["status"].get("value_localized") or "",
            program_name=state["ProgramID"].get("value_localized") or "",
            door_open=state.get("signalDoor"),
            light_on={1: True, 2: False}.get(state.get("light")),
            timer_set=any(state.get("remainingTime") or ()),
            raw=state,
        )
        self._log_change(result)
        return result

    def accepted_actions(self) -> dict:
        """What the oven accepts at this moment, as Miele sends it."""
        return self._api("GET", self._path("actions")) or {}

    def listed_programs(self) -> list[dict]:
        """What the oven lists, as Miele sends it. It may fail while the oven is off."""
        return self._api("GET", self._path("programs?language=en")) or []

    @property
    def time_left(self) -> float | None:
        """Seconds until the running stage is stopped, once its timer has started."""
        if (timer := self._time_left) is None:
            return None
        left, since, counting = timer
        return max(0.0, left - (self._clock() - since if counting else 0))

    def cook(
        self,
        program_id: int,
        celsius: int,
        seconds: float,
        preheat: bool = True,
        cancel: threading.Event | None = None,
    ) -> None:
        """Run one stage and stop it. Raises OvenError if it did not complete.

        With preheat, the time starts when the oven is hot; without, as soon as it runs.
        """
        self.validate(program_id, celsius, seconds)
        with self._exclusive():
            try:
                state = self.read()
            except READ_ERRORS as error:
                raise NotReady(f"cannot read the oven: {self.clean(error)}") from error
            if not state.ready:
                raise NotReady("the oven must be on, at the main menu, with MobileStart lit")
            self._reset()
            self._cancel = cancel or threading.Event()
            if self._cancel.is_set():
                raise Cancelled("stopped before anything was sent")
            try:
                self._start(program_id, celsius)
                self._tell(Kind.HEATING, "The oven is heating.")
                if preheat:
                    self._wait_until_hot(program_id, celsius)
                self._tell(Kind.HOT, f"The timer started: {seconds:g} s.")
                self._hold(program_id, seconds)
                if not self._stop(program_id):
                    raise OvenError("STOP was not confirmed")
            except BaseException as error:  # also Ctrl+C: never leave the oven heating
                self._make_safe(program_id, shut_off=isinstance(error, UserTimeout))
                raise
            finally:
                self._time_left = None
            self._tell(Kind.STAGE_DONE, "The stage is done and the oven has stopped heating.")

    def stop(self) -> bool:
        """End cooking that was not started by a running cook(), e.g. after a server restart."""
        with self._exclusive():
            state = self.read()
            if not state.cooking:
                raise NotReady("the oven is not cooking")
            return self._stop(state.program) or self._shut_off()

    def shut_off(self) -> bool:
        """Turn the oven off. True if it is confirmed off, or on without any program."""
        with self._exclusive():
            return self._shut_off()

    # --- Stage -------------------------------------------------------------

    def _start(self, program_id: int, celsius: int) -> None:
        # No duration: with one, STOP does not end the program (see docs/oven-behavior.md).
        try:
            body = {"programId": program_id, "temperature": celsius}
            self._api("PUT", self._path("programs"), body)
        except miele.ApiError as error:
            raise Refused(f"the oven refused the program: {self.clean(error)}") from error
        except (OSError, http.client.HTTPException) as error:
            log.warning("no answer to the program (%s); watching, not resending", error)
        self._load_pending = True

        spent, may_start, seen = 0.0, True, False
        while spent < START_LIMIT_SECONDS:
            state, elapsed = self._next(program_id)
            if state is None or not self._user_since:
                spent += elapsed
            if state is None:
                continue
            if state.program != program_id:
                if seen or state.program:
                    raise ChangedAtOven("the program was cancelled or changed at the oven")
                continue
            seen, self._load_pending = True, False
            if state.status == RUNNING and state.target == celsius:
                return
            # The program's default target shows first, so wait for ours.
            if state.status == PAUSED and state.target == celsius and may_start:
                may_start = self._send_start()
        raise OvenError("the oven did not start")

    def _send_start(self) -> bool:
        """Returns whether START may be sent again: only after a clear refusal."""
        try:
            self._act({"processAction": START})
        except miele.ApiError as error:
            # Normal right after an OK on the display: the oven starts by itself.
            log.info("START refused: %s", self.clean(error))
            return True
        except (OSError, http.client.HTTPException) as error:
            log.warning("no answer to START (%s); watching, not resending", error)
        return False

    def _wait_until_hot(self, program_id: int, celsius: int) -> None:
        spent = 0.0
        while spent < PREHEAT_LIMIT_SECONDS:
            state, elapsed = self._next(program_id)
            if state is None or not self._user_since:
                spent += elapsed
            if state is None:
                continue
            self._require_ours(state, program_id)
            if (
                state.status == RUNNING
                and state.phase == "Process running"
                and state.target == celsius
                and (state.celsius or 0) >= celsius - 1
            ):
                return
        raise OvenError(f"the oven was not hot after {PREHEAT_LIMIT_SECONDS / 60:g} minutes")

    def _hold(self, program_id: int, seconds: float) -> None:
        cooked, counting = 0.0, True
        while cooked < seconds:
            self._time_left = (seconds - cooked, self._last_poll, counting)
            state, elapsed = self._next(program_id, seconds - cooked)
            # Without contact, assume it is still cooking; time paused does not count.
            counting = state is None or state.status == RUNNING
            if counting:
                cooked += elapsed
            if state is not None:
                self._require_ours(state, program_id)

    @staticmethod
    def _require_ours(state: OvenState, program_id: int) -> None:
        if state.program != program_id or state.status in (OFF, ENDED):
            raise ChangedAtOven("the program was cancelled or changed at the oven")

    # --- Watching ----------------------------------------------------------

    def _next(self, program_id: int, limit: float = POLL_SECONDS) -> tuple[OvenState | None, float]:
        """Wait, then read. Returns (state or None if unreadable, seconds since the last read)."""
        self._wait(self._cancel, min(POLL_SECONDS, limit))
        if self._cancel.is_set():
            raise Cancelled("stopped by the user")
        state = self._try_read()
        now = self._clock()
        elapsed, self._last_poll = now - self._last_poll, now
        if state is not None:
            self._track_user(state, program_id)
        if self._user_since and now - self._user_since >= self.user_wait_seconds:
            minutes = self.user_wait_seconds / 60
            message = f"Nobody responded at the oven for {minutes:g} minutes. Shutting it off."
            self._tell(Kind.USER_TIMEOUT, message)
            raise UserTimeout(message)
        return state, elapsed

    def _track_user(self, state: OvenState, program_id: int) -> None:
        # A pause while cooking also needs someone; before cooking it is the normal wait for START.
        paused = state.status == PAUSED and self._was_running
        if state.status == RUNNING:
            self._was_running = True
        if state.program == program_id and (state.waits_for_user or paused):
            self._waiting_polls += 1
            if self._waiting_polls == 2 and not self._user_since:  # ignore a passing state
                self._user_since = self._clock()
                hint = KNOWN_MESSAGES.get(program_id, "") if state.loaded_not_started else ""
                what = "The oven has paused." if paused else "The oven is waiting for you."
                text = "Please go to it and follow its display to confirm."
                self._tell(Kind.USER_NEEDED, " ".join(filter(None, (what, hint, text))))
        else:
            self._waiting_polls = 0
            if self._user_since:
                self._user_since = None
                if state.program == program_id:
                    self._tell(Kind.USER_RESPONDED, "Thank you. The oven is no longer waiting.")

    def _try_read(self) -> OvenState | None:
        try:
            state = self.read()
        except READ_ERRORS as error:
            log.warning("status read failed: %s", self.clean(error))
            self._lost_since = self._lost_since or self._clock()
            if not self._lost_told and self._clock() - self._lost_since >= LOST_CONTACT_SECONDS:
                self._lost_told = True
                message = "No contact with the oven. It may still be heating: go and check it."
                self._tell(Kind.LOST_CONTACT, message)
            return None
        if self._lost_told:
            self._tell(Kind.CONTACT_RESTORED, "Contact with the oven is back.")
        self._lost_since, self._lost_told = None, False
        return state

    def _wait_for(self, done: Callable[[OvenState], bool], seconds: float) -> OvenState | None:
        end = self._clock() + seconds
        while True:
            state = self._try_read()
            if state is not None and done(state):
                return state
            if self._clock() >= end:
                return None
            self._sleep(CONFIRM_POLL_SECONDS)

    # --- Ending ------------------------------------------------------------

    def _stop(self, program_id: int) -> bool:
        """Send STOP until the oven confirms that our program is gone."""

        def ended(state: OvenState) -> bool:
            return state.program != program_id

        def reducing_steam(state: OvenState) -> bool:
            return "steam reduction" in state.phase.lower()

        for _ in range(3):  # repeating a STOP is safe, unlike a start
            if not self._try_act({"processAction": STOP}):
                self._sleep(CONFIRM_POLL_SECONDS)
            state = self._wait_for(lambda s: ended(s) or reducing_steam(s), STOP_LIMIT_SECONDS)
            if state and not ended(state):
                state = self._wait_for(ended, STEAM_REDUCTION_LIMIT_SECONDS)
            if state:
                return True
        return False

    def _make_safe(self, program_id: int, shut_off: bool) -> None:
        """After a problem: make sure our program is not cooking."""
        if self._load_pending:  # sent, but not seen yet: it may still appear
            self._wait_for(lambda s: s.program == program_id, LOAD_LIMIT_SECONDS)
        state = self._wait_for(lambda s: True, LOST_CONTACT_SECONDS)
        if state and state.program != program_id:
            return  # it ended, or someone chose something else: the person at the oven wins
        # STOP is not offered for a program that is only loaded; shutting off clears it.
        only_loaded = state is not None and state.loaded_not_started
        if not shut_off and not only_loaded and self._stop(program_id):
            return
        self._shut_off()

    def _shut_off(self) -> bool:
        state = self._try_read()
        if state and state.status in (RUNNING, PAUSED) and state.program != CLEANING_PROGRAM:
            self._stop(state.program)  # ends the heating fastest
        for _ in range(3):
            state = self._try_read()
            already_off = state is not None and state.status == OFF
            if already_off or self._try_act({"powerOff": True}):
                break
            self._sleep(POLL_SECONDS)
        # With "Automatic rinse" on, a power off started the cleaning program instead.
        state = self._wait_for(lambda s: s.status == OFF or s.rinsing, SHUT_OFF_LIMIT_SECONDS)
        state = state or self._try_read()
        if state and state.status == OFF:
            self._tell(Kind.SHUT_OFF, "The oven is off.")
            return True
        if state and state.idle:
            self._tell(Kind.SHUT_OFF, "The oven is not heating. It is still on, with no program.")
            return True
        if state and state.program == CLEANING_PROGRAM:
            self._tell(Kind.SHUT_OFF, "The oven is not cooking. It is running its cleaning program.")
            return False
        message = "COULD NOT CONFIRM THAT THE OVEN IS OFF. TURN IT OFF BY HAND."
        self._tell(Kind.NOT_CONFIRMED_SAFE, message)
        return False

    # --- Helpers -----------------------------------------------------------

    def _log_change(self, s: OvenState) -> None:
        """Only what changed the oven's situation; the temperature alone would log every reading."""
        now = (s.status, s.program, s.phase, s.target, s.wants_attention, s.mobile_start)
        if now != self._logged:
            self._logged = now
            log.info(
                "oven: status %s %s, program %s %s, phase %r, %s C, target %s C, "
                "wants attention: %s, MobileStart: %s",
                s.status, s.status_name, s.program, s.program_name, s.phase, s.celsius, s.target,
                s.wants_attention, s.mobile_start,
            )  # fmt: skip

    def _reset(self) -> None:
        self._user_since: float | None = None
        self._waiting_polls = 0
        self._was_running = False
        self._load_pending = False
        self._lost_since: float | None = None
        self._lost_told = False
        self._last_poll = self._clock()

    def _exclusive(self) -> "_Exclusive":
        return _Exclusive(self._busy)

    @staticmethod
    def validate(program_id: int, celsius: int, seconds: float) -> None:
        program = PROGRAMS.get(program_id)
        if not program:
            raise ValueError(f"program {program_id} is not in {CAPABILITIES_FILE.name}")
        low, high, step = program["min_c"], program["max_c"], program["step_c"]
        if not low <= celsius <= high or (celsius - low) % step:
            raise ValueError(f"{program['name']} takes {low} to {high} C in steps of {step}")
        if not 0 < seconds <= program["max_minutes"] * 60:
            raise ValueError(f"{program['name']} runs for up to {program['max_minutes'] // 60} h")

    def _path(self, suffix: str) -> str:
        return miele.device_path(self.device_id, suffix)

    @staticmethod
    def _api(method: str, path: str, body: dict | None = None):
        return miele.api(method, path, body)

    def _act(self, body: dict) -> None:
        log.info("action %s", body)
        self._api("PUT", self._path("actions"), body)

    def _try_act(self, body: dict) -> bool:
        try:
            self._act(body)
            return True
        except READ_ERRORS as error:
            log.warning("action %s failed: %s", body, self.clean(error))
            return False

    def _tell(self, kind: Kind, message: str) -> None:
        log.info("%s: %s", kind, message)
        try:
            self._notify(Event(kind, message))
        except Exception:  # a broken notification must never stop the control of the oven
            log.exception("could not notify the user")

    @staticmethod
    def _celsius(zones: list | None) -> float | None:
        raw = zones[0]["value_raw"] if zones else None
        return None if raw is None or raw <= miele.NO_VALUE else raw / 100

    @staticmethod
    def clean(error: Exception) -> str:
        return miele.hide_serial(str(error))  # Miele puts it in messages

    # Replaced in the tests.
    _clock = staticmethod(time.monotonic)
    _sleep = staticmethod(time.sleep)
    _wait = staticmethod(threading.Event.wait)  # a sleep that ends when the event is set


class _Exclusive:
    """One command at a time: two stages at once would fight over the oven."""

    def __init__(self, lock: threading.Lock):
        self.lock = lock

    def __enter__(self) -> None:
        if not self.lock.acquire(blocking=False):
            raise NotReady("another command is already controlling the oven")

    def __exit__(self, *_) -> None:
        self.lock.release()
