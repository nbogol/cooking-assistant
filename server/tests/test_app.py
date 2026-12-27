"""The runner and the REST API against the fake oven, with real threads and a fast clock."""

import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import config
import miele_api
import oven_control as oc
import pages as pages_module
import runner as runner_module
from main import create_app
from oven_control import OvenControl
from runner import Runner
from tests.fake_oven import SERIAL, STOP, FakeOven

BAKE = {"program_id": 36, "celsius": 50, "minutes": 1}
STEAM = {"program_id": 8, "celsius": 100, "minutes": 2}
SOUS_VIDE = {"program_id": 72, "celsius": 70, "minutes": 1}


class AppTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOven()
        self.at = None  # called with the fake oven at every wait, in the run's thread
        lock = threading.Lock()

        def api(*args):
            with lock:
                return self.fake.api(*args)

        def sleep(seconds):
            time.sleep(0.001)
            with lock:
                self.fake.sleep(seconds)
            if self.at:
                self.at(self.fake)

        for patch in (
            mock.patch.object(miele_api, "api", api),
            mock.patch.object(OvenControl, "_clock", staticmethod(lambda: self.fake.now)),
            mock.patch.object(OvenControl, "_sleep", staticmethod(sleep)),
            mock.patch.object(OvenControl, "_wait", staticmethod(lambda _, s: sleep(s))),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.note = Path(folder.name) / "started.json"
        self.runner = self.new_runner()
        client = TestClient(create_app(self.runner), base_url="http://localhost")
        self.client = client.__enter__()
        self.pages = client.app.state.pages
        self.pages.connect()
        self.addCleanup(client.__exit__, None, None, None)

    def new_runner(self):
        return Runner(lambda notify: OvenControl(SERIAL, notify), self.note)

    def start(self, *steps):
        return self.client.post("/api/run", json={"steps": steps})

    def finish(self):
        self.runner._thread.join(10)
        self.assertFalse(self.runner.active)
        return self.runner.snapshot()

    def states(self):
        return [step["state"] for step in self.runner.snapshot()["steps"]]

    def test_two_steps_in_order(self):
        self.assertEqual(self.start(BAKE, STEAM).status_code, 202)
        self.assertEqual(self.finish()["state"], "done")
        self.assertEqual(self.states(), ["done", "done"])
        go = {"processAction": 1}
        self.assertEqual(self.fake.sent, [
            {"programId": 36, "temperature": 50}, go, STOP,
            {"programId": 8, "temperature": 100}, go, STOP,
        ])  # fmt: skip

    def test_stop_while_heating_and_cooking(self):
        for wanted in ("starting", "heating", "cooking"):
            with self.subTest(wanted=wanted):
                self.fake.sent.clear()

                def press(_, wanted=wanted):
                    if self.states()[0] == wanted and self.fake.sent:
                        self.runner.stop()

                self.at = press
                self.start(BAKE, STEAM)
                self.assertEqual(self.finish()["state"], "stopped")
                self.assertEqual(self.states(), ["stopped", "pending"])
                self.assertEqual((self.fake.program, self.fake.sent[-1]), (0, STOP))

    def test_stop_between_steps_is_not_lost(self):
        real = Runner._wait_until_ready

        def press(runner):
            runner.stop()
            real(runner)

        with mock.patch.object(Runner, "_wait_until_ready", press):
            self.start(BAKE, STEAM)
            self.assertEqual(self.finish()["state"], "stopped")
        self.assertEqual(self.fake.sent[-1], STOP)
        self.assertEqual(self.states(), ["done", "stopped"])

    def test_failure_ends_the_run(self):
        self.fake.refuse_program = True
        self.start(BAKE, STEAM)
        run = self.finish()
        self.assertEqual((run["state"], self.states()), ("failed", ["failed", "pending"]))
        self.assertNotIn(SERIAL, json.dumps(run))
        self.assertEqual(len(self.fake.sent), 1)

    def test_not_ready_for_the_next_step(self):
        def dark(fake):
            fake.mobile = STOP not in fake.sent

        self.at = dark
        limits = config.settings.run.model_copy(
            update={"ready_limit_seconds": 0.05, "ready_poll_seconds": 0.01}
        )
        fast = config.settings.model_copy(update={"run": limits})
        real = OvenControl._stop

        def stop(control, program_id):
            result = real(control, program_id)
            self.fake.mobile = False
            return result

        with (
            mock.patch.object(runner_module, "settings", fast),
            mock.patch.object(OvenControl, "_stop", stop),
        ):
            self.start(BAKE, STEAM)
            self.assertEqual(self.finish()["state"], "failed")
        self.assertEqual(self.states(), ["done", "failed"])
        self.assertEqual(self.fake.sent[-1], STOP)

    def test_clear_the_last_run(self):
        self.fake.stop_works = self.fake.power_works = False
        hold = threading.Event()
        self.at = lambda _: hold.wait(5)
        self.start(BAKE)
        self.assertEqual(self.client.delete("/api/run").status_code, 409)
        hold.set()
        self.assertEqual(self.finish()["state"], "failed")
        self.assertEqual(self.client.delete("/api/run").status_code, 200)
        status = self.client.get("/api/status").json()
        self.assertIsNone(status["run"])
        self.assertEqual(status["alerts"][0]["level"], "danger")  # the oven may still be hot
        self.assertTrue(self.note.exists())

    def test_only_one_run(self):
        hold = threading.Event()
        self.at = lambda _: hold.wait(5)
        self.assertEqual(self.start(BAKE).status_code, 202)
        self.assertEqual(self.start(STEAM).status_code, 409)
        status = self.client.get("/api/status").json()
        self.assertEqual((status["can_start"], status["can_stop"]), (False, True))
        self.assertEqual(self.client.post("/api/stop").status_code, 202)
        self.assertFalse(self.client.get("/api/status").json()["can_stop"])
        hold.set()
        self.assertEqual(self.finish()["state"], "stopped")

    def test_bad_steps_send_nothing(self):
        bad = (
            {**BAKE, "celsius": 52}, {**BAKE, "celsius": 300}, {**BAKE, "minutes": 0},
            {**BAKE, "minutes": 721}, {**BAKE, "program_id": 10}, {**BAKE, "minutes": "5"},
            {**BAKE, "minutes": True}, {**BAKE, "extra": 1},
        )  # fmt: skip
        for step in bad:
            with self.subTest(step=step):
                self.assertEqual(self.start(BAKE, step).status_code, 422)
        self.assertEqual(self.start().status_code, 422)
        self.assertEqual(self.start(*[BAKE] * 21).status_code, 422)
        self.assertEqual(self.fake.sent, [])

    def test_oven_not_ready_or_unreachable(self):
        self.fake.mobile = False
        self.assertEqual(self.start(BAKE).status_code, 409)
        self.fake.offline = lambda: True
        self.assertEqual(self.start(BAKE).status_code, 503)
        self.assertEqual(self.client.get("/api/options").status_code, 503)
        status = self.client.get("/api/status?live=true").json()
        self.assertFalse(status["can_start"])
        self.assertIsNotNone(status["error"])
        self.assertEqual(self.fake.sent, [])

    def test_shutdown_stops_the_oven(self):
        cooking = threading.Event()
        self.at = lambda fake: fake.heating and cooking.set()
        self.start({**BAKE, "minutes": 700})
        self.assertTrue(cooking.wait(5))
        self.runner.shutdown()
        self.assertEqual((self.fake.program, self.fake.sent[-1]), (0, STOP))
        self.assertEqual(self.start(BAKE).status_code, 409)

    def test_alert_while_the_oven_waits(self):
        self.fake.asks_ok, self.fake.ok_after = True, 100
        seen = []
        self.at = lambda _: seen.append([a["level"] for a in self.runner.alerts()])
        self.start(SOUS_VIDE)
        self.assertEqual(self.finish()["state"], "done")
        self.assertIn(["attention"], seen)
        self.assertEqual(self.runner.alerts(), [])

    def test_alarm_stays_until_the_oven_is_seen_idle(self):
        self.fake.stop_works = self.fake.power_works = False
        self.start(BAKE)
        self.assertEqual(self.finish()["state"], "failed")
        status = self.client.get("/api/status").json()
        self.assertEqual(status["alerts"][0]["level"], "danger")
        self.assertTrue(status["can_stop"])
        self.fake.program, self.fake.status = 0, oc.OFF
        self.runner.saw(self.runner.control.read(), time.monotonic())
        self.assertEqual(self.runner.alerts(), [])

    def test_stop_without_a_run(self):
        self.assertEqual(self.client.post("/api/stop").status_code, 409)
        self.fake.program, self.fake.status, self.fake.started = 36, oc.RUNNING, 1
        self.assertTrue(self.client.get("/api/status?live=true").json()["can_stop"])
        self.assertEqual(self.client.post("/api/stop").status_code, 202)
        self.assertEqual(self.finish()["state"], "stopped")
        self.assertEqual((self.fake.program, self.fake.sent), (0, [STOP]))

    def test_miele_is_asked_only_when_wanted_or_needed(self):
        with mock.patch.object(self.fake, "api", wraps=self.fake.api) as asked:
            status = self.client.get("/api/status").json()
            self.assertEqual((status["can_start"], status["polling_required"]), (False, False))
            self.assertEqual(asked.call_count, 0)
            self.assertTrue(self.client.get("/api/status?live=true").json()["can_start"])
            self.assertEqual(asked.call_count, 1)

    def test_everything_miele_sent_reaches_the_page(self):
        sent = {**self.fake.state(), "elapsedTime": [0, 1], "something_new": 5}
        with mock.patch.object(self.fake, "state", lambda: sent):
            oven = self.client.get("/api/status?live=true").json()["oven"]
        self.assertEqual(oven["raw"], sent)

    def test_connect_keeps_the_device_details(self):
        ident = {"type": {"value_raw": 31}, "deviceIdentLabel": {"techType": "DGC7440"}}
        with mock.patch.object(miele_api, "api", lambda *_: {SERIAL: {"ident": ident}}):
            control = OvenControl.connect(lambda _: None)
        self.assertEqual((control.device_id, control.ident), (SERIAL, ident))

    def test_quiet_when_idle_or_silent_but_not_when_in_use(self):
        def quiet(status, program):
            self.fake.status, self.fake.program, self.fake.started = status, program, 1
            return self.runner.control.read().quiet

        for status, program, wanted in (
            (oc.ON, 0, True), (oc.OFF, 0, True), (oc.ENDED, 36, True), (oc.NOT_CONNECTED, 0, True),
            (oc.RUNNING, 36, False), (oc.PAUSED, 36, False), (oc.ON, 72, False),
            (oc.RUNNING, oc.CLEANING_PROGRAM, False),
        ):  # fmt: skip
            with self.subTest(status=status, program=program):
                self.assertEqual(quiet(status, program), wanted)
        self.fake.offline = lambda: True
        self.assertTrue(self.client.get("/api/status?live=true").json()["quiet"])

    def limits(self, section, **values):
        """Shorter limits for the pages and the runner."""
        part = getattr(config.settings, section).model_copy(update=values)
        fast = config.settings.model_copy(update={section: part})
        for module in (pages_module, runner_module):
            patch = mock.patch.object(module, "settings", fast)
            patch.start()
            self.addCleanup(patch.stop)

    def until(self, done):
        end = time.monotonic() + 10
        while not done():
            self.assertLess(time.monotonic(), end, "it did not happen")
            time.sleep(0.01)

    def cook_by_hand(self):
        self.fake.program, self.fake.status, self.fake.started = 36, oc.RUNNING, 1
        self.assertTrue(self.client.get("/api/status?live=true").json()["oven"]["cooking"])

    def test_losing_the_last_page_stops_the_run(self):
        self.limits("web", page_lost_seconds=0.1)
        self.start({**BAKE, "minutes": 700})
        self.pages.connect()
        self.pages.disconnect()
        time.sleep(1.2)
        self.assertTrue(self.runner.running)  # the other page is still there
        self.pages.disconnect()
        self.until(lambda: not self.runner.active)
        self.assertEqual((self.fake.program, self.fake.sent[-1]), (0, STOP))
        self.assertIn("no enabled page", self.runner.snapshot()["message"])

    def test_a_reload_does_not_stop_the_run(self):
        self.limits("web", page_lost_seconds=3)
        self.start({**BAKE, "minutes": 700})
        self.pages.disconnect()
        self.assertTrue(self.client.get("/api/status").json()["attach"])
        self.pages.connect()
        time.sleep(1.2)
        self.assertTrue(self.runner.running)

    def test_disable_stops_a_run(self):
        self.start({**BAKE, "minutes": 700})
        self.until(lambda: self.fake.heating)
        self.assertTrue(self.note.exists())
        self.assertTrue(self.client.get("/api/status").json()["oven"]["started_here"])
        self.assertEqual(self.client.post("/api/disable").status_code, 202)
        self.assertEqual(self.finish()["state"], "stopped")
        self.assertEqual((self.fake.program, self.fake.sent[-1]), (0, STOP))
        self.assertFalse(self.note.exists())

    def test_a_program_started_by_hand_goes_on(self):
        self.limits("web", page_lost_seconds=0.1)
        self.start(BAKE)  # the same program, finished here before
        self.assertEqual(self.finish()["state"], "done")
        self.fake.sent.clear()
        self.cook_by_hand()
        self.assertFalse(self.client.get("/api/status").json()["oven"]["started_here"])
        self.client.post("/api/disable")
        self.pages.disconnect()
        time.sleep(1.2)
        self.pages.close()
        self.runner.shutdown()
        self.assertEqual((self.fake.program, self.fake.sent), (36, []))

    def test_after_a_crash_only_our_program_is_stopped(self):
        for program, timer, stopped in ((36, [0, 0], True), (36, [0, 9], False), (8, [0, 0], False)):
            with self.subTest(program=program, timer=timer):
                self.note.write_text('{"program_id": 36, "timer_set": false}')
                self.fake.sent.clear()
                self.fake.program, self.fake.status, self.fake.started = program, oc.RUNNING, 1
                real = type(self.fake).state
                self.fake.state = lambda t=timer: {**real(self.fake), "remainingTime": t}
                restarted = self.new_runner()
                restarted.end_leftover()
                if restarted._thread:
                    restarted._thread.join(10)
                self.assertEqual(self.fake.sent, [STOP] if stopped else [])
                self.assertFalse(self.note.exists())

    def test_after_a_crash_without_contact_there_is_an_alarm(self):
        self.note.write_text('{"program_id": 36, "timer_set": false}')
        self.fake.offline = lambda: True
        restarted = self.new_runner()
        restarted.end_leftover()
        self.assertEqual(restarted.alerts()[0]["level"], "danger")
        self.assertTrue(self.note.exists())

    def test_disable_sends_nothing_to_an_idle_oven(self):
        self.client.post("/api/disable")
        self.assertEqual((self.runner.snapshot(), self.fake.sent), (None, []))

    def test_the_stop_is_repeated_when_contact_comes_back(self):
        self.limits("oven", unsafe_retry_seconds=0.1)
        self.start({**BAKE, "minutes": 700})
        self.until(lambda: self.fake.heating)
        self.fake.offline = lambda: True
        self.client.post("/api/disable")
        self.until(lambda: self.runner.alerts() and not self.runner.active)
        self.assertEqual(self.runner.snapshot()["state"], "failed")
        self.fake.offline = lambda: False
        self.until(lambda: not self.runner.active and not self.runner.alerts())
        self.assertEqual(self.fake.program, 0)

    def test_no_run_without_a_page(self):
        self.pages.disconnect()
        self.assertEqual(self.start(BAKE).status_code, 409)
        self.assertEqual(self.fake.sent, [])

    def test_a_run_requires_polling(self):
        hold = threading.Event()
        self.at = lambda _: hold.wait(5)
        self.start(BAKE)
        status = self.client.get("/api/status").json()  # a page that was not enabled
        self.assertTrue(status["polling_required"])
        self.assertFalse(status["quiet"])
        self.assertIsNotNone(status["oven"])
        hold.set()
        self.assertEqual(self.finish()["state"], "done")
        self.assertFalse(self.client.get("/api/status").json()["polling_required"])

    def test_other_websites_are_refused(self):
        for headers in ({"origin": "https://evil.example"}, {"origin": "null"}):
            response = self.client.post("/api/run", json={"steps": [BAKE]}, headers=headers)
            self.assertEqual(response.status_code, 403)
        foreign = {"origin": "https://evil.example"}
        self.assertEqual(self.client.get("/api/connected", headers=foreign).status_code, 403)
        self.assertEqual(
            self.client.get("/api/status", headers={"host": "evil.example"}).status_code, 400
        )
        self.assertEqual(self.fake.sent, [])


class TokenTests(unittest.TestCase):
    def test_parallel_requests_renew_the_token_once(self):
        saved = {"provider": "legacy", "access_token": "old", "refresh_token": "r", "expires_at": 0}
        files = mock.MagicMock()
        files.read_text.side_effect = lambda: json.dumps(saved)

        def renew(provider, fields):
            time.sleep(0.02)
            saved.update(access_token="new", expires_at=time.time() + 3600)
            return dict(saved)

        tokens = []
        with (
            mock.patch.object(miele_api, "TOKEN_FILE", files),
            mock.patch.object(miele_api, "_request_tokens", side_effect=renew) as renewals,
        ):
            threads = [
                threading.Thread(target=lambda: tokens.append(miele_api._access_token()))
                for _ in range(8)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((tokens, renewals.call_count), (["new"] * 8, 1))


class MieleLogTests(unittest.TestCase):
    def call(self, answer, *args, **kwargs):
        with (
            mock.patch.object(miele_api.urllib.request, "urlopen", side_effect=[answer]),
            self.assertLogs("miele_api", "DEBUG") as logs,
        ):
            try:
                miele_api._http(*args, **kwargs)
            except (miele_api.ApiError, OSError):
                pass
        return "\n".join(logs.output)

    @staticmethod
    def answer(body):
        response = mock.MagicMock(status=200)
        response.__enter__.return_value = response
        response.read.return_value = body
        return response

    def test_request_and_answer_without_serial_or_token(self):
        text = self.call(
            self.answer(f'{{"id": "{SERIAL}", "light": 1}}'.encode()),
            "PUT", f"https://x/devices/{SERIAL}/actions", {"Authorization": "Bearer TOKEN"},
            b'{"processAction": 2}',
        )  # fmt: skip
        for part in ("-> PUT https://x/devices/<serial>/actions", '"processAction": 2',
                     "HTTP 200", '"light": 1'):  # fmt: skip
            self.assertIn(part, text)
        self.assertNotIn(SERIAL, text)
        self.assertNotIn("TOKEN", text)

    def test_secret_bodies_are_left_out(self):
        error = urllib.error.HTTPError("https://x", 400, "", {}, io.BytesIO(b'{"e": "SECRET"}'))
        for answer in (self.answer(b'{"access_token": "SECRET"}'), error):
            with self.subTest(answer=answer):
                text = self.call(answer, "POST", "https://x/token", {}, b"s=SECRET", secret=True)
                self.assertIn("POST https://x/token", text)
                self.assertNotIn("SECRET", text)

    def test_no_answer_is_logged(self):
        text = self.call(TimeoutError("timed out"), "GET", "https://x/state", {})
        self.assertIn("no answer", text)


class ConfigTests(unittest.TestCase):
    def test_new_step_is_valid(self):
        step = config.settings.web.new_step
        OvenControl.validate(step.program_id, step.celsius, step.minutes * 60)

    def test_unknown_and_wrong_keys_are_refused(self):
        data = config.settings.model_dump()
        for change in ({"typo_seconds": 1}, {"poll_seconds": 0}, {"poll_seconds": "soon"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                config.Settings.model_validate({**data, "oven": {**data["oven"], **change}})


if __name__ == "__main__":
    unittest.main()
