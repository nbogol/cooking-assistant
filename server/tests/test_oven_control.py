"""The control library against a fake oven with a fast clock."""

import threading
import unittest
from unittest import mock

import oven_control as oc
from oven_control import Kind, OvenControl, miele
from tests.fake_oven import OFF, SERIAL, STOP, FakeOven


class Tests(unittest.TestCase):
    def oven(self, **options):
        fake = FakeOven(**options)
        self.events = []
        patches = (
            mock.patch.object(miele, "api", fake.api),
            mock.patch.object(OvenControl, "_clock", staticmethod(lambda: fake.now)),
            mock.patch.object(OvenControl, "_sleep", staticmethod(fake.sleep)),
            mock.patch.object(OvenControl, "_wait", staticmethod(lambda _, s: fake.sleep(s))),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return fake, OvenControl(SERIAL, self.events.append)

    def kinds(self):
        return [event.kind for event in self.events]

    def test_stage_runs_and_stops(self):
        fake, control = self.oven()
        control.cook(36, 50, 60)
        program = {"programId": 36, "temperature": 50}
        self.assertEqual(fake.sent, [program, {"processAction": 1}, STOP])
        self.assertEqual(self.kinds(), [Kind.HEATING, Kind.HOT, Kind.STAGE_DONE])
        self.assertAlmostEqual(fake.now - fake.started, 100, delta=8)

    def test_user_confirms_in_time(self):
        fake, control = self.oven(asks_ok=True, ok_after=600)
        control.cook(72, 70, 60)
        self.assertEqual(self.kinds()[:2], [Kind.USER_NEEDED, Kind.USER_RESPONDED])
        self.assertIn("rack on level 2", self.events[0].message)
        self.assertEqual(self.kinds()[-1], Kind.STAGE_DONE)
        self.assertNotIn(OFF, fake.sent)

    def test_nobody_comes_for_15_minutes(self):
        fake, control = self.oven(asks_ok=True)
        told = {}
        control._notify = lambda e: (self.events.append(e), told.setdefault(e.kind, fake.now))
        with self.assertRaises(oc.UserTimeout):
            control.cook(72, 70, 60)
        self.assertEqual(self.kinds().count(Kind.USER_NEEDED), 1)
        self.assertLess(told[Kind.USER_NEEDED] - fake.loaded, 25)
        waited = told[Kind.USER_TIMEOUT] - told[Kind.USER_NEEDED]
        self.assertAlmostEqual(waited, 15 * 60, delta=oc.POLL_SECONDS + 1)
        self.assertEqual(self.kinds()[1:], [Kind.USER_TIMEOUT, Kind.SHUT_OFF])
        self.assertEqual(fake.sent[1:], [OFF])
        self.assertEqual((fake.status, self.events[-1].message), (oc.OFF, "The oven is off."))

    def test_cleaning_after_a_shut_off_is_reported_and_left_alone(self):
        fake, control = self.oven(asks_ok=True)
        fake.rinses = True
        with self.assertRaises(oc.UserTimeout):
            control.cook(72, 70, 60)
        self.assertEqual(fake.sent[1:], [OFF])
        self.assertIn("cleaning program", self.events[-1].message)

    def test_ok_pressed_just_after_the_timeout_is_still_stopped(self):
        fake, control = self.oven(asks_ok=True)

        def late_ok(event):
            self.events.append(event)
            if event.kind == Kind.USER_TIMEOUT:
                fake.status, fake.started = oc.RUNNING, fake.now

        control._notify = late_ok
        with self.assertRaises(oc.UserTimeout):
            control.cook(72, 70, 60)
        self.assertFalse(fake.heating)
        self.assertEqual(fake.sent[1:], [STOP, OFF])

    def test_user_cancels_at_the_oven(self):
        fake, control = self.oven(asks_ok=True, cancel_after=60)
        with self.assertRaises(oc.ChangedAtOven):
            control.cook(72, 70, 60)
        self.assertEqual(len(fake.sent), 1)

    def test_start_refused_because_oven_starts_itself(self):
        fake, control = self.oven()
        fake.start_refused = True

        def self_start():
            if {"processAction": 1} in fake.sent and not fake.started:
                fake.status, fake.started = oc.RUNNING, fake.now

        fake.hooks.append(self_start)
        control.cook(36, 50, 60)
        self.assertEqual(self.kinds()[-1], Kind.STAGE_DONE)

    def test_unanswered_start_is_not_sent_twice(self):
        fake, control = self.oven()
        fake.drop_start = True
        control.cook(36, 50, 60)
        self.assertEqual(fake.sent.count({"processAction": 1}), 1)

    def test_attention_while_cooking(self):
        for responds in (True, False):
            with self.subTest(responds=responds):
                fake, control = self.oven()

                def water():
                    age = fake.now - fake.started
                    if fake.heating or fake.status == oc.PAUSED and fake.started:
                        fake.signal = 100 < age and (age < 200 or not responds)

                fake.hooks.append(water)
                if responds:
                    control.cook(8, 100, 600)
                    self.assertIn(Kind.USER_RESPONDED, self.kinds())
                else:
                    with self.assertRaises(oc.UserTimeout):
                        control.cook(8, 100, 7200)
                self.assertEqual(self.kinds().count(Kind.USER_NEEDED), 1)
                self.assertFalse(fake.heating)

    def test_paused_time_does_not_count_as_cooking(self):
        fake, control = self.oven()

        def door():
            if fake.started and fake.program:
                paused = 100 <= fake.now - fake.started < 400
                fake.status = oc.PAUSED if paused else oc.RUNNING

        fake.hooks.append(door)
        control.cook(36, 50, 200)
        self.assertGreater(fake.now - fake.started, 40 + 200 + 290)
        self.assertIn(Kind.USER_NEEDED, self.kinds())

    def test_lost_contact_alarm_and_recovery(self):
        fake, control = self.oven()
        fake.offline = lambda: fake.started and 60 < fake.now - fake.started < 160
        control.cook(36, 50, 300)
        self.assertEqual(self.kinds().count(Kind.LOST_CONTACT), 1)
        self.assertIn(Kind.CONTACT_RESTORED, self.kinds())
        self.assertAlmostEqual(fake.now - fake.started, 340, delta=12)

    def test_contact_never_returns(self):
        fake, control = self.oven()
        fake.offline = lambda: fake.started and fake.now - fake.started > 60
        with self.assertRaises(oc.OvenError):
            control.cook(36, 50, 60)
        self.assertEqual(self.kinds()[-1], Kind.NOT_CONFIRMED_SAFE)
        self.assertIn("BY HAND", self.events[-1].message)

    def test_stop_fails_then_power_off(self):
        fake, control = self.oven()
        fake.stop_works = False
        with self.assertRaises(oc.OvenError):
            control.cook(36, 50, 60)
        self.assertIn(OFF, fake.sent)
        self.assertFalse(fake.heating)

    def test_nothing_works(self):
        fake, control = self.oven()
        fake.stop_works = fake.power_works = False
        with self.assertRaises(oc.OvenError):
            control.cook(36, 50, 60)
        self.assertEqual(self.kinds()[-1], Kind.NOT_CONFIRMED_SAFE)

    def test_cancel_and_keyboard_interrupt_stop_the_oven(self):
        for error in (oc.Cancelled, KeyboardInterrupt):
            with self.subTest(error=error):
                fake, control = self.oven()
                fired, cancel = [], threading.Event()

                def interrupt():
                    if fake.started and fake.now - fake.started > 60 and not fired:
                        fired.append(1)
                        if error is KeyboardInterrupt:
                            raise KeyboardInterrupt
                        cancel.set()

                fake.hooks.append(interrupt)
                with self.assertRaises(error):
                    control.cook(36, 50, 600, cancel=cancel)
                self.assertEqual(fake.sent[-1], STOP)
                self.assertFalse(fake.heating)

    def test_cancel_while_waiting_for_user_clears_the_program(self):
        fake, control = self.oven(asks_ok=True)
        cancel = threading.Event()
        fake.hooks.append(lambda: fake.now > 60 and cancel.set())
        with self.assertRaises(oc.Cancelled):
            control.cook(72, 70, 60, cancel=cancel)
        self.assertEqual(fake.program, 0)

    def test_unlinked_account_raises_the_alarm_instead_of_exiting(self):
        fake, control = self.oven()
        real = fake.api

        def api(*args):
            if fake.started and fake.now - fake.started > 60:
                fake.now += 1
                raise miele.NotLinked("not linked")
            return real(*args)

        with mock.patch.object(miele, "api", api), self.assertRaises(oc.OvenError):
            control.cook(36, 50, 60)
        self.assertEqual(self.kinds()[-1], Kind.NOT_CONFIRMED_SAFE)

    def test_not_ready_sends_nothing(self):
        for change in ({"mobile": False}, {"status": oc.OFF}, {"program": 72}, {"program": 334}):
            with self.subTest(change=change):
                fake, control = self.oven()
                vars(fake).update(change)
                with self.assertRaises(oc.NotReady):
                    control.cook(36, 50, 60)
                self.assertEqual(fake.sent, [])

    def test_bad_values_send_nothing(self):
        fake, control = self.oven()
        nan = float("nan")
        for values in ((10, 225, 60), (36, 235, 60), (36, 52, 60), (36, 50, 0), (36, 50, nan)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                control.cook(*values)
        self.assertEqual(fake.sent, [])

    def test_refused_program_hides_the_serial(self):
        fake, control = self.oven()
        fake.refuse_program = True
        with self.assertRaises(oc.Refused) as caught:
            control.cook(36, 50, 60)
        self.assertNotIn(SERIAL, str(caught.exception))
        self.assertEqual(len(fake.sent), 1)

    def test_broken_notification_does_not_stop_control(self):
        fake, control = self.oven()
        control._notify = mock.Mock(side_effect=RuntimeError)
        with self.assertLogs("oven_control", "ERROR"):
            control.cook(36, 50, 60)
        self.assertEqual(fake.sent[-1], STOP)

    def test_only_one_command_at_a_time(self):
        _, control = self.oven()
        with control._exclusive(), self.assertRaises(oc.NotReady):
            control.cook(36, 50, 60)

    def test_cancel_before_the_program_shows_up_still_removes_it(self):
        fake, control = self.oven()
        cancel, state = threading.Event(), fake.state

        def slow_to_appear():
            shown = state()
            if fake.loaded and fake.now - fake.loaded < 5:
                shown["ProgramID"], shown["status"] = {"value_raw": 0}, {"value_raw": oc.ON}
            return shown

        fake.state = slow_to_appear
        control._wait = lambda event, seconds: cancel.set()  # pressed right after sending
        with self.assertRaises(oc.Cancelled):
            control.cook(36, 50, 60, cancel=cancel)
        self.assertEqual((fake.program, fake.sent[-1]), (0, STOP))

    def test_cancel_wakes_a_real_wait_at_once(self):
        event = threading.Event()
        threading.Timer(0.05, event.set).start()
        self.assertTrue(OvenControl._wait(event, 30))

    def test_stop_ends_cooking_nobody_is_watching(self):
        fake, control = self.oven()
        with self.assertRaises(oc.NotReady):
            control.stop()
        fake.program, fake.status, fake.started = 36, oc.RUNNING, 1
        self.assertTrue(control.stop())
        self.assertEqual((fake.program, fake.sent), (0, [STOP]))

    def test_time_left_counts_down(self):
        fake, control = self.oven()
        seen = []
        fake.hooks.append(lambda: seen.append(control.time_left))
        control.cook(36, 50, 60)
        left = [value for value in seen if value is not None]
        self.assertEqual(left, sorted(left, reverse=True))
        self.assertAlmostEqual(left[0], 50, delta=2)
        self.assertIsNone(control.time_left)


if __name__ == "__main__":
    unittest.main()
