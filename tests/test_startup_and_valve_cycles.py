import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
import app.api.piUtils as piUtils
import app.api.routes as routes


class TestStartupAndValveCycles(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app_context = self.app.app_context()
        self.app_context.push()

        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()
        piUtils.cancel_pump_timers()
        piUtils.heatingValveOpen = False
        piUtils.coolingValveOpen = False
        piUtils.reset_temperature_control_state()
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils._set_heater_relay(False)
        piUtils._set_peltiers_relay(False)
        piUtils.heatingPump(False)
        piUtils.coolingPump(False)
        piUtils.mixer(False)
        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None

    def tearDown(self):
        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()
        piUtils.cancel_pump_timers()
        piUtils.heatingValveOpen = False
        piUtils.coolingValveOpen = False
        piUtils.reset_temperature_control_state()
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils._set_heater_relay(False)
        piUtils._set_peltiers_relay(False)
        piUtils.heatingPump(False)
        piUtils.coolingPump(False)
        piUtils.mixer(False)
        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None
        self.app_context.pop()

    def wait_for(self, condition, timeout=1.0, interval=0.01):
        start = time.time()
        while time.time() - start < timeout:
            if condition():
                return True
            time.sleep(interval)
        return condition()

    # -------------------------------------------------------------------------
    # 1. EXACT VALVE STEP TABLES (HEATING & COOLING)
    # -------------------------------------------------------------------------
    def test_exact_heating_valve_step_counts_all_transitions(self):
        """
        Verify exact heating valve step counts:
        - open <-> closed : HEAT_VALVE_STEP_AMOUNT (118)
        - open -> 90% closed : HEAT_VALVE_OPEN_TO_90_STEPS (90)
        - 90% closed (from open) -> closed : opens fully (90->100, 86), pauses 1.0s, then closes fully (100->0, 118)
        - closed -> 90% closed : opens fully (0->100, 118), pauses 1.0s, then moves to 90% closed (100->90, 90), origin="open"
        - 90% closed (from open) -> open : HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS (86)
        - legacy 90% closed (from closed) -> open/closed : uses HEAT_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS (92)
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        piUtils.heatingValveOpen = True
        piUtils.heatingValvePosition = 100
        piUtils.heatingValve90Origin = None
        piUtils._last_synced_heating_valve_open = True

        self.assertEqual(piUtils.VALVE_MULTI_STAGE_DELAY, 1.0)

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step, \
             patch("app.api.piUtils.time.sleep") as mock_sleep:

            # 100 -> 90 : close (dir=1) - single stage, no inter-stage sleep
            piUtils.setHeatingValvePosition(90)
            mock_step.assert_called_once_with(6, 13, 19, 1, piUtils.HEAT_VALVE_OPEN_TO_90_STEPS)
            mock_sleep.assert_not_called()
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.heatingValve90Origin, "open")

            # 90 (from open) -> 0 : open fully (dir=0), stop 1.0s, then close fully (dir=1)
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.setHeatingValvePosition(0)
            self.assertEqual(
                events,
                [
                    ("step", (6, 13, 19, 0, piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS)),
                    ("sleep", 1.0),
                    ("step", (6, 13, 19, 1, piUtils.HEAT_VALVE_STEP_AMOUNT)),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertIsNone(piUtils.heatingValve90Origin)

            # 0 -> 90 : open fully (dir=0), stop 1.0s, then close to 90% closed (dir=1)
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.setHeatingValvePosition(90)
            self.assertEqual(
                events,
                [
                    ("step", (6, 13, 19, 0, piUtils.HEAT_VALVE_STEP_AMOUNT)),
                    ("sleep", 1.0),
                    ("step", (6, 13, 19, 1, piUtils.HEAT_VALVE_OPEN_TO_90_STEPS)),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.heatingValve90Origin, "open")

            # 90 (arrived via full open) -> 100 : open (dir=0)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setHeatingValvePosition(100)
            mock_step.assert_called_once_with(6, 13, 19, 0, piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS)
            mock_sleep.assert_not_called()
            self.assertEqual(piUtils.heatingValvePosition, 100)

            # Full travel 100 -> 0 -> 100 : 118 each
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setHeatingValvePosition(0)
            mock_step.assert_called_once_with(6, 13, 19, 1, piUtils.HEAT_VALVE_STEP_AMOUNT)
            mock_sleep.assert_not_called()

            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setHeatingValvePosition(100)
            mock_step.assert_called_once_with(6, 13, 19, 0, piUtils.HEAT_VALVE_STEP_AMOUNT)
            mock_sleep.assert_not_called()

            # Reversal: 100 -> 90 -> 100
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setHeatingValvePosition(90)
            mock_step.assert_called_once_with(6, 13, 19, 1, piUtils.HEAT_VALVE_OPEN_TO_90_STEPS)
            mock_step.reset_mock()
            piUtils.setHeatingValvePosition(100)
            mock_step.assert_called_once_with(6, 13, 19, 0, piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS)
            mock_sleep.assert_not_called()

            # 0 -> 90 (via full open) -> 0 : each transition goes via 100% with 1.0s stop
            piUtils.setHeatingValvePosition(0)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setHeatingValvePosition(90)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(6, 13, 19, 0, piUtils.HEAT_VALVE_STEP_AMOUNT),
                    unittest.mock.call(6, 13, 19, 1, piUtils.HEAT_VALVE_OPEN_TO_90_STEPS),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            self.assertEqual(piUtils.heatingValve90Origin, "open")
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setHeatingValvePosition(0)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(6, 13, 19, 0, piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS),
                    unittest.mock.call(6, 13, 19, 1, piUtils.HEAT_VALVE_STEP_AMOUNT),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertIsNone(piUtils.heatingValve90Origin)

            # Legacy DB state 90 (origin="closed") -> 0 still opens fully using from-closed steps, pauses 1.0s, then closes
            piUtils.heatingValvePosition = 90
            piUtils.heatingValve90Origin = "closed"
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setHeatingValvePosition(0)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(6, 13, 19, 0, piUtils.HEAT_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS),
                    unittest.mock.call(6, 13, 19, 1, piUtils.HEAT_VALVE_STEP_AMOUNT),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertIsNone(piUtils.heatingValve90Origin)

    def test_exact_cooling_valve_step_counts_all_transitions(self):
        """
        Verify exact cooling valve step counts:
        - open <-> closed : COOL_VALVE_STEP_AMOUNT (112)
        - open -> 90% closed : COOL_VALVE_OPEN_TO_90_STEPS (82)
        - 90% closed (from open) -> closed : opens fully (90->100, 90), pauses 1.0s, then closes fully (100->0, 112)
        - closed -> 90% closed : opens fully (0->100, 112), pauses 1.0s, then moves to 90% closed (100->90, 82), origin="open"
        - 90% closed (from open) -> open : COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS (90)
        - legacy 90% closed (from closed) -> open/closed : uses COOL_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS (92)
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        piUtils.coolingValveOpen = True
        piUtils.coolingValvePosition = 100
        piUtils.coolingValve90Origin = None
        piUtils._last_synced_cooling_valve_open = True

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step, \
             patch("app.api.piUtils.time.sleep") as mock_sleep:

            # 100 -> 90 : close (dir=0)
            piUtils.setCoolingValvePosition(90)
            mock_step.assert_called_once_with(25, 24, 23, 0, piUtils.COOL_VALVE_OPEN_TO_90_STEPS)
            mock_sleep.assert_not_called()
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(piUtils.coolingValve90Origin, "open")

            # 90 (from open) -> 0 : open fully (dir=1), stop 1.0s, then close fully (dir=0)
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.setCoolingValvePosition(0)
            self.assertEqual(
                events,
                [
                    ("step", (25, 24, 23, 1, piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS)),
                    ("sleep", 1.0),
                    ("step", (25, 24, 23, 0, piUtils.COOL_VALVE_STEP_AMOUNT)),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertIsNone(piUtils.coolingValve90Origin)

            # 0 -> 90 : open fully (dir=1), stop 1.0s, then close to 90% closed (dir=0)
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.setCoolingValvePosition(90)
            self.assertEqual(
                events,
                [
                    ("step", (25, 24, 23, 1, piUtils.COOL_VALVE_STEP_AMOUNT)),
                    ("sleep", 1.0),
                    ("step", (25, 24, 23, 0, piUtils.COOL_VALVE_OPEN_TO_90_STEPS)),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(piUtils.coolingValve90Origin, "open")

            # 90 (arrived via full open) -> 100 : open (dir=1)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setCoolingValvePosition(100)
            mock_step.assert_called_once_with(25, 24, 23, 1, piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS)
            mock_sleep.assert_not_called()
            self.assertEqual(piUtils.coolingValvePosition, 100)

            # Full travel 100 -> 0 -> 100 : COOL_VALVE_STEP_AMOUNT each
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setCoolingValvePosition(0)
            mock_step.assert_called_once_with(25, 24, 23, 0, piUtils.COOL_VALVE_STEP_AMOUNT)
            mock_sleep.assert_not_called()

            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setCoolingValvePosition(100)
            mock_step.assert_called_once_with(25, 24, 23, 1, piUtils.COOL_VALVE_STEP_AMOUNT)
            mock_sleep.assert_not_called()

            # Reversal: 100 -> 90 -> 100
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setCoolingValvePosition(90)
            mock_step.assert_called_once_with(25, 24, 23, 0, piUtils.COOL_VALVE_OPEN_TO_90_STEPS)
            mock_step.reset_mock()
            piUtils.setCoolingValvePosition(100)
            mock_step.assert_called_once_with(25, 24, 23, 1, piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS)
            mock_sleep.assert_not_called()

            # 0 -> 90 (via full open) -> 0 : each transition goes via 100% with 1.0s stop
            piUtils.setCoolingValvePosition(0)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setCoolingValvePosition(90)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(25, 24, 23, 1, piUtils.COOL_VALVE_STEP_AMOUNT),
                    unittest.mock.call(25, 24, 23, 0, piUtils.COOL_VALVE_OPEN_TO_90_STEPS),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            self.assertEqual(piUtils.coolingValve90Origin, "open")
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setCoolingValvePosition(0)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(25, 24, 23, 1, piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS),
                    unittest.mock.call(25, 24, 23, 0, piUtils.COOL_VALVE_STEP_AMOUNT),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertIsNone(piUtils.coolingValve90Origin)

            # Legacy DB state 90 (origin="closed") -> 0 still opens fully using from-closed steps, pauses 1.0s, then closes
            piUtils.coolingValvePosition = 90
            piUtils.coolingValve90Origin = "closed"
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.setCoolingValvePosition(0)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(25, 24, 23, 1, piUtils.COOL_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS),
                    unittest.mock.call(25, 24, 23, 0, piUtils.COOL_VALVE_STEP_AMOUNT),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertIsNone(piUtils.coolingValve90Origin)

    def test_automated_heating_stable_cooling_stable_heating_exact_steps(self):
        """
        Verify exact step sequence during automated control:
        1. Heating active (heat=100, cool=0) -> stabilize -> heat 100->90, cool 0->100->(1s)->90
        2. Cooling triggered -> heat 90(open)->100->(1s)->0, cool 90(open)->100
        3. Stabilize -> heat 0->100->(1s)->90, cool 100->90
        4. Heating triggered -> cool 90(open)->100->(1s)->0, heat 90(open)->100
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        piUtils.heatingValveOpen = False
        piUtils.coolingValveOpen = False
        piUtils.reset_temperature_control_state()

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step, \
             patch("app.api.piUtils.time.sleep") as mock_sleep:

            # 1. Trigger heating (heat 0->100: 118 open; cool stays 0)
            for _ in range(3):
                piUtils.applyTemperatureControl(24.0, 26.0, tolerance=0.5, secondary_temp=24.5)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            mock_step.assert_called_once_with(6, 13, 19, 0, piUtils.HEAT_VALVE_STEP_AMOUNT)
            mock_sleep.assert_not_called()

            # 2. Stabilize -> both valves go to 90% closed: heat 100->90, cool 0->100->(1s stop)->90
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(6, 13, 19, 1, piUtils.HEAT_VALVE_OPEN_TO_90_STEPS),
                    unittest.mock.call(25, 24, 23, 1, piUtils.COOL_VALVE_STEP_AMOUNT),
                    unittest.mock.call(25, 24, 23, 0, piUtils.COOL_VALVE_OPEN_TO_90_STEPS),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)

            # 3. Trigger cooling (3 readings): readings 1 & 2 must NOT move valves from 90% closed
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, secondary_temp=27.5)
            piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, secondary_temp=27.5)
            mock_step.assert_not_called()
            mock_sleep.assert_not_called()

            # Reading 3 triggers cooling -> heat 90(open)->100->(1s stop)->0, cool 90(open)->100
            piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, secondary_temp=27.5)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(6, 13, 19, 0, piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS),
                    unittest.mock.call(6, 13, 19, 1, piUtils.HEAT_VALVE_STEP_AMOUNT),
                    unittest.mock.call(25, 24, 23, 1, piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)

            # 4. Stabilize -> heat 0->100->(1s stop)->90, cool 100->90
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(6, 13, 19, 0, piUtils.HEAT_VALVE_STEP_AMOUNT),
                    unittest.mock.call(6, 13, 19, 1, piUtils.HEAT_VALVE_OPEN_TO_90_STEPS),
                    unittest.mock.call(25, 24, 23, 0, piUtils.COOL_VALVE_OPEN_TO_90_STEPS),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)

            # 5. Trigger heating -> cool 90(open)->100->(1s stop)->0, heat 90(open)->100
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            for _ in range(3):
                piUtils.applyTemperatureControl(24.0, 26.0, tolerance=0.5, secondary_temp=24.5)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(25, 24, 23, 1, piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS),
                    unittest.mock.call(25, 24, 23, 0, piUtils.COOL_VALVE_STEP_AMOUNT),
                    unittest.mock.call(6, 13, 19, 0, piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)

    # -------------------------------------------------------------------------
    # 2. INITIAL STARTUP SEQUENCE & FULL ADJUSTMENT PHASE
    # -------------------------------------------------------------------------
    def test_initial_startup_priming_then_heating_tank_gate_before_main_tank_heating(self):
        """
        Verify complete initial startup lifecycle:
        1. Both valves close (0%), heater/peltiers OFF, both heating & cooling pumps ON for STARTUP_PUMP_DURATION.
        2. After priming finishes, both pumps turn OFF, cooling peltiers activate (ALWAYS ON),
           heater activates after 3 consecutive low heating tank readings.
        3. Even while main tank needs heating (24C vs 26C), heating valve MUST remain CLOSED (0%)
           until heating tank reaches user setpoint (40C) for 3 consecutive readings (which also deactivates heater).
        4. Once heating tank reaches setpoint, main tank heating valve opens (100%, cooling valve 0%).
        5. System remains in adjustment phase until heating tank, main tank temp, AND DO are all adjusted,
           then enters STARTUP_PHASE_RUNNING with both valves at 90% closed and peltiers still ON.
        """
        orig_startup = piUtils.STARTUP_PUMP_DURATION
        piUtils.STARTUP_PUMP_DURATION = 0.08
        try:
            # Start with cooling valve open (default) to verify startup closes it
            piUtils.coolingValveOpen = True
            piUtils.coolingValvePosition = 100
            piUtils._last_synced_cooling_valve_open = True
            piUtils.heatingValveOpen = False
            piUtils.heatingValvePosition = 0
            piUtils._last_synced_heating_valve_open = False

            piUtils.begin_initial_startup(self.app)

            # Phase 1: Priming
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_PRIMING)
            self.assertTrue(piUtils.is_startup_adjusting())
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils.peltiersActive)

            # Control ticks during priming must NOT open valves or activate heater/peltiers
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=25.0,
                heating_tank_setpoint=40.0,
                do_level=5.0,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils.peltiersActive)

            # Wait for 2m 15s (shortened to 80ms) priming to finish
            self.assertTrue(
                self.wait_for(lambda: piUtils.startupPhase == piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST, timeout=0.4)
            )
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)
            self.assertTrue(piUtils.peltiersActive)
            self.assertTrue(piUtils._peltiers_always_on)

            # Phase 2: Heating tank adjusts first (3 consecutive low readings turn heater ON)
            for i in range(2):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    secondary_temp=22.0,
                    heating_tank_temp=30.0,
                    heating_tank_setpoint=40.0,
                    do_level=6.0,
                    do_setpoint=7.2,
                )
                self.assertFalse(piUtils.heaterActive)
                self.assertEqual(piUtils.heatingValvePosition, 0)
                self.assertEqual(piUtils.coolingValvePosition, 0)

            # 3rd low reading activates heater, valves STILL closed
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=30.0,
                heating_tank_setpoint=40.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertTrue(piUtils.heaterActive)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)

            # Heating tank reaches 38.0C (2.0C below 40.0C setpoint):
            # During initial heating tank adjustment, heater turns OFF IMMEDIATELY on the 1st reading!
            # Startup still stays in HEATING_TANK_ADJUST (still showing Adjusting, valves closed)
            # until optimal range (>= 39.0C) is reached.
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=38.0,
                heating_tank_setpoint=40.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)

            # If temp drops back below 38.0C, turning heater back ON still waits for 3 consecutive readings
            for _ in range(2):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    secondary_temp=22.0,
                    heating_tank_temp=37.5,
                    heating_tank_setpoint=40.0,
                    do_level=6.0,
                    do_setpoint=7.2,
                )
                self.assertFalse(piUtils.heaterActive)
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=37.5,
                heating_tank_setpoint=40.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertTrue(piUtils.heaterActive)

            # First reading back >= 38.0C turns heater OFF immediately again
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=38.1,
                heating_tank_setpoint=40.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)

            # Residual heat coasts into optimal range (>= 39.0C) for 3 consecutive readings -> unlocks valves!
            for _ in range(2):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    secondary_temp=22.0,
                    heating_tank_temp=39.4,
                    heating_tank_setpoint=40.0,
                    do_level=6.0,
                    do_setpoint=7.2,
                )
                self.assertFalse(piUtils.heaterActive)
                self.assertEqual(piUtils.heatingValvePosition, 0)
                self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)

            # 3rd consecutive reading in optimal range -> heating tank adjusted, enters MAIN_ADJUST
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=39.8,
                heating_tank_setpoint=40.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

            # Phase 3: Main tank needs heating (3 readings -> opens heating valve 100%, cooling valve 0%)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    secondary_temp=23.0,
                    heating_tank_temp=40.0,
                    heating_tank_setpoint=40.0,
                    do_level=6.0,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertTrue(piUtils.peltiersActive)  # Cooling system stays always ON

            # Main tank reaches setpoint (26.0C) while DO is still low (6.0 vs 7.2)
            # Both valves move to 90% closed, but startup is NOT finished yet until DO adjusts!
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                secondary_temp=26.0,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertTrue(piUtils._startup_main_temp_ready)
            self.assertFalse(piUtils._startup_do_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertTrue(piUtils.peltiersActive)

            # Verify routes.update_adjusting_state_for_reading reflects startup readiness
            routes.update_adjusting_state_for_reading(
                {"temperature": 26.0, "heating_tank_temperature": 40.0, "dissolved_oxygen": 6.0},
                {"temperature_setpoint": 26.0, "heating_tank_setpoint": 40.0, "dissolved_oxygen_setpoint": 7.2},
            )
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
            self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

            # Now DO reaches setpoint (7.2) -> ALL parameters adjusted -> enters RUNNING!
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                secondary_temp=26.0,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertTrue(piUtils._startup_do_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_RUNNING)
            self.assertFalse(piUtils.is_startup_adjusting())
            self.assertTrue(piUtils.peltiersActive)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.STARTUP_PUMP_DURATION = orig_startup

    def test_initial_startup_cooling_main_tank_still_waits_for_heating_tank(self):
        """
        Even though the cooling system (8 peltiers) is ALWAYS activated after priming,
        if the main tank requires cooling during initial adjustment, the cooling valve
        MUST still wait (stay CLOSED 0%) until the heating tank reaches its user setpoint.
        """
        orig_startup = piUtils.STARTUP_PUMP_DURATION
        piUtils.STARTUP_PUMP_DURATION = 0.05
        try:
            piUtils.begin_initial_startup(self.app)
            self.assertTrue(
                self.wait_for(lambda: piUtils.startupPhase == piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST, timeout=0.3)
            )
            self.assertTrue(piUtils.peltiersActive)

            # Main tank is very hot (31C vs 26C setpoint), heating tank still cold (28C vs 40C)
            for _ in range(5):
                piUtils.run_automated_control_cycle(
                    temperature=31.0,
                    temp_setpoint=26.0,
                    secondary_temp=30.0,
                    heating_tank_temp=28.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                # Cooling valve MUST stay closed while heating tank is still adjusting!
                self.assertEqual(piUtils.coolingValvePosition, 0)
                self.assertEqual(piUtils.heatingValvePosition, 0)
                self.assertTrue(piUtils.peltiersActive)

            # Heating tank reaches 40C for 3 consecutive readings -> unlocks main tank adjustment
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=31.0,
                    temp_setpoint=26.0,
                    secondary_temp=30.0,
                    heating_tank_temp=40.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

            # Now main tank cooling triggers and opens cooling valve (100%) while heating valve stays 0%
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=31.0,
                    temp_setpoint=26.0,
                    secondary_temp=30.0,
                    heating_tank_temp=40.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.STARTUP_PUMP_DURATION = orig_startup

    # -------------------------------------------------------------------------
    # 3. 50s VALVE-OPEN -> CLOSE -> 2m 15s REFILL -> REOPEN REPEAT & STABILIZATION
    # -------------------------------------------------------------------------
    def test_valve_open_50s_refill_cycle_repeats_and_stabilizes_cleanly(self):
        """
        Verify:
        - Valve opens (100%), stays open for VALVE_OPEN_MAX_DURATION (50s -> 0.06s in test),
        - Closes (0%, 118 steps), turns on pump for PUMP_REFILL_DURATION (135s -> 0.08s in test),
        - Turns off pump, reopens valve (100%, 118 steps) and REPEATS the cycle!
        - If main tank stabilizes BEFORE 50s on a later cycle, cancels timer and sets both valves to 90% closed.
        """
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.06
        piUtils.PUMP_REFILL_DURATION = 0.08
        try:
            for _ in range(3):
                piUtils.applyTemperatureControl(23.0, 26.0, tolerance=0.5, secondary_temp=24.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertFalse(piUtils.heatingPumpActive)

            # Cycle 1: 50s timeout -> closes heating valve (0%) and turns heating pump ON
            self.assertTrue(self.wait_for(lambda: piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # Control ticks during refill must keep heating valve closed
            piUtils.applyTemperatureControl(23.0, 26.0, tolerance=0.5, secondary_temp=24.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertTrue(piUtils.heatingPumpActive)

            # Cycle 1 refill finishes -> pump turns OFF and heating valve reopens (100%)
            self.assertTrue(self.wait_for(lambda: not piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 100)

            # Cycle 2: Repeats automatically -> closes valve & starts pump again!
            self.assertTrue(self.wait_for(lambda: piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # Stabilize main tank DURING Cycle 2 refill -> once refill finishes, both valves move to 90% closed!
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)  # waits for refill to finish
            self.assertTrue(self.wait_for(lambda: not piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(piUtils.heatingValve90Origin, "open")
            self.assertEqual(piUtils.coolingValve90Origin, "open")
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill

    def test_stabilizing_before_50s_moves_to_90_starts_immediate_90s_refill_then_interval(self):
        """
        If main tank reaches setpoint before 50s elapse (transitioning 100% -> 90%):
        - Cancels the 50s open timer and moves both valves to 90% closed.
        - Immediately starts a 1m 30s (VALVE_90_PUMP_RUN_DURATION = 90s) refill on BOTH tanks.
        - After 1m 30s, if valves are still at 90%, turns both pumps OFF and starts VALVE_90_PUMP_INTERVAL.
        - After VALVE_90_PUMP_INTERVAL elapses, turns both pumps ON again for 1m 30s.
        """
        self.assertEqual(piUtils.VALVE_90_PUMP_RUN_DURATION, 90.0)
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        orig_interval = piUtils.VALVE_90_PUMP_INTERVAL
        orig_run = piUtils.VALVE_90_PUMP_RUN_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.25
        piUtils.PUMP_REFILL_DURATION = 0.10
        piUtils.VALVE_90_PUMP_INTERVAL = 0.10
        piUtils.VALVE_90_PUMP_RUN_DURATION = 0.08
        try:
            for _ in range(3):
                piUtils.applyTemperatureControl(29.0, 26.0, tolerance=0.5, secondary_temp=28.0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertIsNotNone(piUtils._valve_open_timer)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)

            # Stabilize before 50s timeout -> 100% -> 90% immediately starts 1m 30s refill on both pumps
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertIsNone(piUtils._valve_open_timer)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)
            self.assertTrue(piUtils._valve_90_pump_active)
            self.assertIsNone(piUtils._valve_90_wait_timer)

            # Subsequent stable tick during 1:30 refill must keep pumps running without resetting timer
            time.sleep(0.03)
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)

            # After 1:30 refill completes -> both pumps turn OFF and VALVE_90_PUMP_INTERVAL wait timer starts
            self.assertTrue(
                self.wait_for(lambda: not piUtils.heatingPumpActive and not piUtils.coolingPumpActive, timeout=0.3)
            )
            self.assertFalse(piUtils._valve_90_pump_active)
            self.assertIsNotNone(piUtils._valve_90_wait_timer)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(piUtils.heatingValvePosition, 90)

            # After VALVE_90_PUMP_INTERVAL elapses -> top-up pumps turn ON again
            self.assertTrue(
                self.wait_for(lambda: piUtils.heatingPumpActive and piUtils.coolingPumpActive, timeout=0.3)
            )
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill
            piUtils.VALVE_90_PUMP_INTERVAL = orig_interval
            piUtils.VALVE_90_PUMP_RUN_DURATION = orig_run

    def test_moving_from_90_to_fully_open_refills_both_pumps_during_50s_then_continues_normal_cycle(self):
        """
        When valves move from 90% closed to fully open (100%):
        - Both heating and cooling pumps turn ON immediately during the 50s open window.
        - At the 50s timeout, the active valve closes (0%), the inactive tank's pump turns OFF,
          and the active tank runs its normal closed-valve refill (PUMP_REFILL_DURATION).
        - After the closed-valve refill completes, the active pump turns OFF, the active valve reopens (100%),
          and the next 50s open window runs normally (pumps OFF during open, then normal refill).
        """
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        orig_interval = piUtils.VALVE_90_PUMP_INTERVAL
        orig_run = piUtils.VALVE_90_PUMP_RUN_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.08
        piUtils.PUMP_REFILL_DURATION = 0.08
        piUtils.VALVE_90_PUMP_INTERVAL = 10.0
        piUtils.VALVE_90_PUMP_RUN_DURATION = 10.0
        try:
            # Start at 90% closed (from 0% -> 90%, waiting on VALVE_90_PUMP_INTERVAL, pumps OFF)
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)

            # Trigger cooling from 90% -> cooling valve 100%, heating valve 0%, BOTH pumps ON immediately for 50s
            for _ in range(3):
                piUtils.applyTemperatureControl(29.0, 26.0, tolerance=0.5, secondary_temp=28.0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)
            self.assertTrue(piUtils._valve_open_refill_active)

            # Another cooling tick during the 50s open window keeps both pumps ON
            piUtils.applyTemperatureControl(29.0, 26.0, tolerance=0.5, secondary_temp=28.0)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)

            # After 50s timeout -> cooling valve closes (0%), heating pump turns OFF, cooling pump stays ON for normal refill
            self.assertTrue(self.wait_for(lambda: piUtils._valve_refill_active == "cooling", timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils._valve_open_refill_active)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)

            # After normal refill finishes -> cooling pump turns OFF, cooling valve reopens (100%),
            # and subsequent 50s open window runs normally with BOTH pumps OFF!
            self.assertTrue(self.wait_for(lambda: not piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)
            self.assertFalse(piUtils._valve_open_refill_active)
            self.assertIsNotNone(piUtils._valve_open_timer)

            # Next 50s timeout closes cooling valve and runs cooling pump only (normal cycle)
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils.heatingPumpActive)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill
            piUtils.VALVE_90_PUMP_INTERVAL = orig_interval
            piUtils.VALVE_90_PUMP_RUN_DURATION = orig_run

    def test_moving_from_90_during_90s_refill_to_heating_open_and_back_to_90(self):
        """
        Verify full round-trip:
        1. Heating valve opens (0% -> 100%, pumps OFF).
        2. Stabilizes mid-50s (100% -> 90%): immediately starts 1:30 refill (both pumps ON).
        3. While 1:30 refill is still active, heating triggers again (90% -> 100%):
           cancels 1:30 timer, keeps both pumps ON for the 50s open window.
        4. At 50s timeout, heating valve closes (0%), cooling pump turns OFF, heating pump runs normal refill.
        Also verify: if stabilizing again mid-50s (100% -> 90%), it restarts the 1:30 refill seamlessly.
        """
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        orig_interval = piUtils.VALVE_90_PUMP_INTERVAL
        orig_run = piUtils.VALVE_90_PUMP_RUN_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.08
        piUtils.PUMP_REFILL_DURATION = 0.08
        piUtils.VALVE_90_PUMP_INTERVAL = 0.12
        piUtils.VALVE_90_PUMP_RUN_DURATION = 0.25
        try:
            # 1. Open heating valve from 0% -> 100% (pumps stay OFF)
            for _ in range(3):
                piUtils.applyTemperatureControl(23.0, 26.0, tolerance=0.5, secondary_temp=24.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)

            # 2. Stabilize before 50s -> 100% -> 90%, immediate 1:30 refill starts
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)
            self.assertTrue(piUtils._valve_90_pump_active)

            # 3. While 1:30 refill is active, trigger heating again (90% -> 100%)
            for _ in range(3):
                piUtils.applyTemperatureControl(23.0, 26.0, tolerance=0.5, secondary_temp=24.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils._valve_90_pump_active)
            self.assertTrue(piUtils._valve_open_refill_active)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)

            # 4. At 50s timeout -> heating valve closes (0%), cooling pump OFF, heating pump runs normal refill
            self.assertTrue(self.wait_for(lambda: piUtils._valve_refill_active == "heating", timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertFalse(piUtils._valve_open_refill_active)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)

            # Wait for refill to finish (heating valve reopens 100%, pumps OFF)
            self.assertTrue(self.wait_for(lambda: not piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 100)

            # Stabilize -> 90% -> trigger heating -> stabilize again mid-50s -> 1:30 refill runs then turns OFF
            piUtils.VALVE_90_PUMP_RUN_DURATION = 0.08
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertTrue(piUtils.heatingPumpActive and piUtils.coolingPumpActive)
            for _ in range(3):
                piUtils.applyTemperatureControl(23.0, 26.0, tolerance=0.5, secondary_temp=24.0)
            self.assertTrue(piUtils._valve_open_refill_active)
            self.assertTrue(piUtils.heatingPumpActive and piUtils.coolingPumpActive)
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertFalse(piUtils._valve_open_refill_active)
            self.assertTrue(piUtils._valve_90_pump_active)
            self.assertTrue(piUtils.heatingPumpActive and piUtils.coolingPumpActive)
            self.assertTrue(
                self.wait_for(lambda: not piUtils.heatingPumpActive and not piUtils.coolingPumpActive, timeout=0.3)
            )
            self.assertIsNotNone(piUtils._valve_90_wait_timer)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill
            piUtils.VALVE_90_PUMP_INTERVAL = orig_interval
            piUtils.VALVE_90_PUMP_RUN_DURATION = orig_run

    def test_maintenance_mode_preserves_50s_open_refill_from_90_percent(self):
        """Entering and exiting maintenance mode during a 90% -> 100% 50s open-window refill resumes it cleanly."""
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.12
        piUtils.PUMP_REFILL_DURATION = 0.08
        try:
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            for _ in range(3):
                piUtils.applyTemperatureControl(29.0, 26.0, tolerance=0.5, secondary_temp=28.0)
            self.assertTrue(piUtils._valve_open_refill_active)
            self.assertTrue(piUtils.heatingPumpActive and piUtils.coolingPumpActive)

            piUtils.enter_maintenance_mode()
            self.assertFalse(piUtils._valve_open_refill_active)
            piUtils.set_maintenance_component("heating_pump", False)
            piUtils.set_maintenance_component("cooling_pump", False)

            piUtils.exit_maintenance_mode()
            self.assertTrue(piUtils._valve_open_refill_active)
            self.assertTrue(piUtils.heatingPumpActive and piUtils.coolingPumpActive)

            # Remaining 50s open timer finishes -> closes cooling valve, turns heating pump OFF, keeps cooling pump ON
            self.assertTrue(self.wait_for(lambda: piUtils._valve_refill_active == "cooling", timeout=0.4))
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)
        finally:
            if piUtils.is_maintenance_mode():
                piUtils.exit_maintenance_mode()
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill

    # -------------------------------------------------------------------------
    # 4. 3-READING HEATER DEACTIVATION FLUCTUATION RESET
    # -------------------------------------------------------------------------
    def test_heater_immediate_off_and_3_reading_on_during_regulation(self):
        """During regulation (post-adjusting), heater turns OFF immediately on 1st reading >= setpoint - 2.0C, and waits for 3 consecutive readings < setpoint - 2.0C to turn back ON."""
        # Turn heater ON (3 readings < 38.0C for 40.0C setpoint)
        for _ in range(3):
            piUtils.applyHeatingTankControl(35.0, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)

        # 1st reading >= 38.0C -> turns OFF immediately
        piUtils.applyHeatingTankControl(38.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)

        # Maintaining: stays OFF at 38.5C and 38.0C
        for _ in range(3):
            piUtils.applyHeatingTankControl(38.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)

        # Drops below 38.0C -> waits for 3 consecutive readings to turn back ON; fluctuation resets counter
        piUtils.applyHeatingTankControl(37.9, setpoint=40.0)
        piUtils.applyHeatingTankControl(37.8, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(38.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_low, 0)

        for _ in range(2):
            piUtils.applyHeatingTankControl(37.9, setpoint=40.0)
            self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(37.9, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)

        # 1st reading back >= 38.0C -> turns OFF immediately again
        piUtils.applyHeatingTankControl(38.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)

    # -------------------------------------------------------------------------
    # 4b. DO ADJUSTMENT DURING PRIMING & HEATING TANK WARMUP + 8m/1.5m 90% PUMP CYCLE
    # -------------------------------------------------------------------------
    def test_do_adjusts_even_while_heating_tank_has_not_finished_adjusting(self):
        """
        Dissolved oxygen control must run immediately during startup priming and while
        the heating tank temperature is still adjusting, even though heating/cooling valves
        remain closed until the heating tank reaches its setpoint.
        """
        orig_startup = piUtils.STARTUP_PUMP_DURATION
        piUtils.STARTUP_PUMP_DURATION = 0.25
        try:
            piUtils.setDoSolenoidValveCount(0)
            piUtils.doBleedValve(100.0)
            piUtils._last_do_trig_time = 0.0

            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_PRIMING)

            # Low DO (6.0 vs 7.2) during priming -> DO solenoid opens & bleed closes 50%,
            # while heating/cooling valves remain closed (0%)
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=25.0,
                heating_tank_setpoint=40.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils._dosvcounter, 1)
            self.assertAlmostEqual(piUtils.doBleedValvePercent, 50.0, places=1)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # Wait for priming to end -> enters HEATING_TANK_ADJUST (heating tank still cold at 28C)
            self.assertTrue(
                self.wait_for(lambda: piUtils.startupPhase == piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST, timeout=0.6)
            )
            piUtils._last_do_trig_time = 0.0
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=28.0,
                heating_tank_setpoint=40.0,
                do_level=6.5,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils._dosvcounter, 2)
            self.assertAlmostEqual(piUtils.doBleedValvePercent, 0.0, places=1)
            self.assertFalse(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # DO reaches setpoint (7.2) while heating tank is STILL adjusting (30C < 40C)
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=30.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils._dosvcounter, 0)
            self.assertEqual(piUtils.doBleedValvePercent, 100.0)
            self.assertTrue(piUtils._startup_do_ready)
            self.assertFalse(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.STARTUP_PUMP_DURATION = orig_startup

    def test_valves_at_90_percent_for_8_minutes_enable_pumps_for_1_5_minutes_then_turn_off(self):
        """
        Verify default timing constants (380s wait, 1.5m = 90s run) and behavior:
        - When both valves remain at 90% closed for VALVE_90_PUMP_INTERVAL, BOTH heating and
          cooling pumps turn ON for VALVE_90_PUMP_RUN_DURATION, then turn OFF, and repeat.
        - Leaving 90% closed (e.g. triggering cooling) cancels the 90% cycle and transitions into
          the 50s open-window refill with both pumps ON.
        """
        self.assertEqual(piUtils.VALVE_90_PUMP_INTERVAL, 380.0)
        self.assertEqual(piUtils.VALVE_90_PUMP_RUN_DURATION, 90.0)

        orig_interval = piUtils.VALVE_90_PUMP_INTERVAL
        orig_run = piUtils.VALVE_90_PUMP_RUN_DURATION
        piUtils.VALVE_90_PUMP_INTERVAL = 0.08
        piUtils.VALVE_90_PUMP_RUN_DURATION = 0.08
        try:
            # Stabilize main tank -> both valves move to 90% closed and 8m timer starts
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)

            # Subsequent stable readings must NOT reset the 8m wait timer
            time.sleep(0.03)
            piUtils.applyTemperatureControl(26.1, 26.0, tolerance=0.5, secondary_temp=26.0)

            # After 8m (80ms) -> BOTH heating & cooling pumps turn ON while valves remain at 90%
            self.assertTrue(
                self.wait_for(lambda: piUtils.heatingPumpActive and piUtils.coolingPumpActive, timeout=0.3)
            )
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)

            # After 1.5m (80ms) -> BOTH pumps turn OFF
            self.assertTrue(
                self.wait_for(lambda: not piUtils.heatingPumpActive and not piUtils.coolingPumpActive, timeout=0.3)
            )
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)

            # Repeats again after another 8m (80ms)
            self.assertTrue(
                self.wait_for(lambda: piUtils.heatingPumpActive and piUtils.coolingPumpActive, timeout=0.3)
            )

            # Triggering cooling from 90% cancels the 90%-closed top-up cycle and transitions into the 50s open-window refill
            for _ in range(3):
                piUtils.applyTemperatureControl(28.5, 26.0, tolerance=0.5, secondary_temp=28.0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)
            self.assertTrue(piUtils._valve_open_refill_active)
            self.assertFalse(piUtils._valve_90_pump_active)
            self.assertIsNone(piUtils._valve_90_wait_timer)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_90_PUMP_INTERVAL = orig_interval
            piUtils.VALVE_90_PUMP_RUN_DURATION = orig_run

    def test_adjusting_setpoint_during_initial_priming_never_activates_heater_or_cooler(self):
        """
        While initial startup refill pumps are still ON (STARTUP_PHASE_PRIMING),
        adjusting the temperature or heating tank setpoint (via API or direct calls)
        must NOT activate the heater, peltier cooler, or open heating/cooling valves.
        """
        orig_startup = piUtils.STARTUP_PUMP_DURATION
        piUtils.STARTUP_PUMP_DURATION = 0.25
        try:
            client = self.app.test_client()
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_PRIMING)
            self.assertTrue(piUtils.heatingPumpActive)
            self.assertTrue(piUtils.coolingPumpActive)
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils.peltiersActive)

            # User adjusts setpoints via web API during initial refill
            res = client.post(
                "/api/controls/sliders",
                json={"temperature_setpoint": 25.0, "heating_tank_setpoint": 38.0},
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(piUtils.heatingTankSetpoint, 38.0)
            self.assertFalse(piUtils._heating_tank_setpoint_just_set)
            self.assertTrue(res.get_json()["adjusting_state"]["temperature"])
            self.assertTrue(res.get_json()["adjusting_state"]["heating_tank_temperature"])

            # Repeated low/high sensor readings and direct control calls during priming must keep heater & cooler OFF
            for _ in range(5):
                piUtils.applyHeatingTankControl(25.0, setpoint=38.0)
                piUtils.applyTemperatureControl(32.0, 25.0, secondary_temp=30.0)
                piUtils.run_automated_control_cycle(
                    temperature=32.0,
                    temp_setpoint=25.0,
                    secondary_temp=30.0,
                    heating_tank_temp=25.0,
                    heating_tank_setpoint=38.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                self.assertFalse(piUtils.heaterActive)
                self.assertFalse(piUtils.peltiersActive)
                self.assertFalse(piUtils.coolingSystemActive)
                self.assertFalse(piUtils.heatingSystemActive)
                self.assertEqual(piUtils.heatingValvePosition, 0)
                self.assertEqual(piUtils.coolingValvePosition, 0)

            # Once priming finishes, pumps turn OFF and peltiers activate; heater activates after 3 low readings
            self.assertTrue(
                self.wait_for(lambda: piUtils.startupPhase == piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST, timeout=0.6)
            )
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)
            self.assertTrue(piUtils.peltiersActive)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=32.0,
                    temp_setpoint=25.0,
                    secondary_temp=30.0,
                    heating_tank_temp=25.0,
                    heating_tank_setpoint=38.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertTrue(piUtils.heaterActive)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.STARTUP_PUMP_DURATION = orig_startup

    # -------------------------------------------------------------------------
    # 5. MAINTENANCE MODE JS PERCENTAGE VALVE CONTROLS
    # -------------------------------------------------------------------------
    def test_maintenance_js_renders_and_sends_heating_cooling_valve_percentages(self):
        """Verify maintenance.js renders 0%/90% Closed/100% valve pills and sends numeric state payloads."""
        maint_js_path = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "maintenance.js"
        node_script = """
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const code = fs.readFileSync(process.argv[1], "utf8");

function makeClassList() {
  const set = new Set();
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    toggle: (c, force) => (force === undefined ? (set.has(c) ? set.delete(c) : set.add(c)) : (force ? set.add(c) : set.delete(c))),
    contains: (c) => set.has(c),
  };
}

function makeBtn(attrs = {}) {
  const listeners = {};
  return {
    disabled: true,
    textContent: "",
    classList: makeClassList(),
    attrs: Object.assign({}, attrs),
    getAttribute(k) { return this.attrs[k] ?? null; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    addEventListener(evt, fn) { listeners[evt] = fn; },
    click() { if (listeners.click) listeners.click(); },
  };
}

const heatPill = { textContent: "", classList: makeClassList() };
const coolPill = { textContent: "", classList: makeClassList() };
const heatBtns = [0, 90, 100].map((v) => makeBtn({ "data-maint-valve": "heating_valve", "data-maint-valve-value": String(v) }));
const coolBtns = [0, 90, 100].map((v) => makeBtn({ "data-maint-valve": "cooling_valve", "data-maint-valve-value": String(v) }));

const posted = [];
const fetchMock = async (url, opts) => {
  if (opts && opts.method === "POST") {
    const body = JSON.parse(opts.body);
    posted.push({ url, body });
    return {
      ok: true,
      json: async () => ({
        active: true,
        components: {
          heating_valve: body.component === "heating_valve" ? body.state : 0,
          cooling_valve: body.component === "cooling_valve" ? body.state : 100,
          bleed_valve: 0,
        },
      }),
    };
  }
  return { ok: false, json: async () => ({}) };
};

const documentMock = {
  readyState: "complete",
  getElementById(id) {
    if (id === "maint-status-heating_valve") return heatPill;
    if (id === "maint-status-cooling_valve") return coolPill;
    return null;
  },
  querySelector() { return null; },
  querySelectorAll(sel) {
    if (sel === "[data-maint-valve][data-maint-valve-value]") return [...heatBtns, ...coolBtns];
    if (sel === '[data-maint-valve="heating_valve"][data-maint-valve-value]') return heatBtns;
    if (sel === '[data-maint-valve="cooling_valve"][data-maint-valve-value]') return coolBtns;
    return [];
  },
  addEventListener() {},
};

const windowMock = { addEventListener() {} };
const context = vm.createContext({
  window: windowMock,
  document: documentMock,
  fetch: fetchMock,
  console,
  Number,
  Math,
  Boolean,
  Object,
  Array,
  Set,
  String,
  JSON,
});

vm.runInContext(code, context);

windowMock.HatcheryMaintenance.applyState({
  active: true,
  components: { heating_valve: 90, cooling_valve: 100, bleed_valve: 0 },
});
assert.strictEqual(heatPill.textContent, "90% Closed");
assert.strictEqual(heatBtns[1].getAttribute("aria-pressed"), "true");
assert.strictEqual(coolPill.textContent, "100%");
assert.strictEqual(coolBtns[2].getAttribute("aria-pressed"), "true");

// Click cooling valve 90% Closed button -> sends numeric 90
coolBtns[1].click();
setTimeout(() => {
  assert.strictEqual(posted.length, 1);
  assert.strictEqual(posted[0].url, "/api/maintenance/component");
  assert.strictEqual(posted[0].body.component, "cooling_valve");
  assert.strictEqual(posted[0].body.state, 90);
  assert.strictEqual(typeof posted[0].body.state, "number");
  console.log("MAINTENANCE_JS_VALVE_PERCENT_PASSED");
}, 20);
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(maint_js_path)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed: {proc.stderr}\n{proc.stdout}")
        self.assertIn("MAINTENANCE_JS_VALVE_PERCENT_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
