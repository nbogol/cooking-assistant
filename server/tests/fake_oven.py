"""A simulated oven with its own clock, for the tests."""

import oven_control as oc
from oven_control import miele

STOP, OFF = {"processAction": 2}, {"powerOff": True}
SERIAL = "000123456789"


class FakeOven:
    """Behaves as docs/oven-behavior.md describes."""

    def __init__(self, asks_ok=False, ok_after=None, cancel_after=None):
        self.now = 0.0
        self.status, self.program, self.target, self.temp = oc.ON, 0, 0, 30.0
        self.signal, self.mobile = False, True
        self.asks_ok, self.ok_after, self.cancel_after = asks_ok, ok_after, cancel_after
        self.loaded = self.started = self.cleaning = 0.0
        self.sent = []
        self.offline = lambda: False
        self.hooks = []
        self.refuse_program = self.start_refused = self.drop_start = False
        self.stop_works = self.power_works = True
        self.rinses = False

    def sleep(self, seconds):
        self.now += seconds
        for hook in self.hooks:
            hook()

    def tick(self):
        age = self.now - self.loaded
        if self.status == oc.PAUSED and self.asks_ok and age >= 4 and not self.started:
            self.status = oc.ON
        if self.program and self.status == oc.ON and self.program != oc.CLEANING_PROGRAM:
            if self.ok_after and age >= self.ok_after:
                self.status, self.started = oc.RUNNING, self.now
            if self.cancel_after and age >= self.cancel_after:
                self.program = 0
        if self.program == oc.CLEANING_PROGRAM:
            self.signal = self.now - self.cleaning >= 23

    def api(self, method, path, body=None):
        self.now += 0.2
        if self.offline():
            raise TimeoutError("offline")
        self.tick()
        if method == "GET":
            return self.actions() if path.endswith("/actions") else self.state()
        self.sent.append(body)
        if "programId" in body:
            if self.refuse_program:
                raise miele.ApiError(500, f"error on {SERIAL}")
            self.status, self.program = oc.PAUSED, body["programId"]
            self.target = body["temperature"]
            self.loaded, self.started = self.now, 0.0
        elif body == {"processAction": 1}:
            assert self.target_shown() == self.target, "START before the target was confirmed"
            if self.start_refused:
                raise miele.ApiError(400, "START is not available")
            self.status, self.started = oc.RUNNING, self.now
            if self.drop_start:
                raise TimeoutError("no answer")
        elif body == STOP:
            if self.status not in (oc.RUNNING, oc.PAUSED):
                raise miele.ApiError(400, "STOP is not available")
            if self.stop_works:
                self.status, self.program, self.signal = oc.ON, 0, False
        elif body == OFF and self.power_works:
            if self.rinses:
                self.status, self.program, self.cleaning = oc.RUNNING, oc.CLEANING_PROGRAM, self.now
            else:
                self.status, self.program = oc.OFF, 0

    def target_shown(self):
        return self.target if self.now - self.loaded > 2 else 160

    def actions(self):
        return {"processAction": []}

    def state(self):
        hot = self.status == oc.RUNNING and self.now - self.started >= 40
        zone = lambda c: [{"value_raw": int(c * 100)}]
        return {
            "status": {"value_raw": self.status},
            "ProgramID": {"value_raw": self.program},
            "programPhase": {"value_localized": "Process running" if hot else ""},
            "temperature": zone(self.target if hot else self.temp),
            "targetTemperature": zone(self.target_shown()) if self.program else [],
            "signalInfo": self.signal,
            "remoteEnable": {"mobileStart": self.mobile},
        }

    @property
    def heating(self):
        return self.program not in (0, oc.CLEANING_PROGRAM) and self.status == oc.RUNNING
