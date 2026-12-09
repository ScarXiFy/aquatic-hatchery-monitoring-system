import unittest
from unittest.mock import MagicMock, patch

import app.api.piUtils as piUtils
from app import create_app


class TestMaintenanceModeBackend(unittest.TestCase):
    def setUp(self):
        # Ensure clean normal-mode state before each test
        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()
        piUtils.cancel_pump_timers()
        piUtils.reset_temperature_control_state()

        # Establish a known non-trivial normal-mode state
        piUtils.heaterActive = True
        piUtils.heatingSystemActive = False
        piUtils.heatingValveOpen = False
        piUtils.heatingValvePosition = 0
        piUtils.heatingValve90Origin = None
        piUtils._last_synced_heating_valve_open = False
        piUtils.coolingValveOpen = True
        piUtils.coolingValvePosition = 100
        piUtils.coolingValve90Origin = None
        piUtils._last_synced_cooling_valve_open = True
        piUtils.coolingSystemActive = True
        piUtils.peltiersActive = True
        piUtils._dosvcounter = 1  # Valve 1 OPEN, Valve 2 CLOSED
        piUtils.doSolenoidValveOpen = True
        piUtils.doBleedValvePercent = 50.0
        piUtils.aeratorFanActive = True
        piUtils.aeratorCoolerFanActive = True
        piUtils.heatingPumpActive = False
        piUtils.coolingPumpActive = True
        piUtils.mixerActive = True
        piUtils.mixingFanActive = True
        piUtils.last_temp_system = "cooling"

    def tearDown(self):
        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()
        piUtils.cancel_pump_timers()

    def test_component_control_rejected_outside_maintenance_mode(self):
        self.assertFalse(piUtils.is_maintenance_mode())
        with self.assertRaises(RuntimeError):
            piUtils.set_maintenance_component("heater", False)

    def test_enter_toggle_all_components_and_revert_on_exit(self):
        state = piUtils.enter_maintenance_mode()
        self.assertTrue(state["active"])
        self.assertEqual(
            state["components"],
            {
                "heater": True,
                "heating_valve": 0,
                "cooling_valve": 100,
                "peltiers": True,
                "aerator_valve_1": True,
                "aerator_valve_2": False,
                "bleed_valve": 50,
                "heating_pump": False,
                "cooling_pump": True,
                "mixing_fan": True,
            },
        )

        # Flip every component to the opposite state in maintenance mode
        piUtils.set_maintenance_component("heater", False)
        piUtils.set_maintenance_component("heating_valve", 100)
        piUtils.set_maintenance_component("cooling_valve", 0)
        piUtils.set_maintenance_component("peltiers", False)
        piUtils.set_maintenance_component("aerator_valve_1", False)
        piUtils.set_maintenance_component("aerator_valve_2", True)
        piUtils.set_maintenance_component("bleed_valve", 100)
        piUtils.set_maintenance_component("heating_pump", True)
        piUtils.set_maintenance_component("cooling_pump", False)
        piUtils.set_maintenance_component("mixing_fan", False)

        # Verify no pump timers were scheduled by opening valves in maintenance mode
        self.assertIsNone(piUtils._heating_pump_start_timer)
        self.assertIsNone(piUtils._cooling_pump_start_timer)
        self.assertIsNone(piUtils._valve_open_timer)

        mid_state = piUtils.get_maintenance_state()
        self.assertEqual(
            mid_state["components"],
            {
                "heater": False,
                "heating_valve": 100,
                "cooling_valve": 0,
                "peltiers": False,
                "aerator_valve_1": False,
                "aerator_valve_2": True,
                "bleed_valve": 100,
                "heating_pump": True,
                "cooling_pump": False,
                "mixing_fan": False,
            },
        )

        # Test discrete heating/cooling valve positions: 0, 90, 100
        for opening in (0, 90, 100):
            h_state = piUtils.set_maintenance_component("heating_valve", opening)
            self.assertEqual(h_state["components"]["heating_valve"], opening)
            c_state = piUtils.set_maintenance_component("cooling_valve", opening)
            self.assertEqual(c_state["components"]["cooling_valve"], opening)

        # Invalid heating/cooling valve positions must raise ValueError
        for valve_name in ("heating_valve", "cooling_valve"):
            for invalid in (33, 50, -1, 101, True, False, "abc"):
                with self.assertRaises(ValueError):
                    piUtils.set_maintenance_component(valve_name, invalid)

        # Test all discrete bleed valve positions: 0, 50, 100
        for opening in (0, 50, 100):
            bleed_state = piUtils.set_maintenance_component("bleed_valve", opening)
            self.assertEqual(bleed_state["components"]["bleed_valve"], opening)

        # Invalid bleed valve openings must raise ValueError
        for invalid in (33, 66, -1, 101, True, "abc"):
            with self.assertRaises(ValueError):
                piUtils.set_maintenance_component("bleed_valve", invalid)

        # Test "both" aerator solenoid valves open and close
        state_both_open = piUtils.set_maintenance_component("aerator_valves_both", True)
        self.assertTrue(state_both_open["components"]["aerator_valve_1"])
        self.assertTrue(state_both_open["components"]["aerator_valve_2"])

        state_both_closed = piUtils.set_maintenance_component("aerator_valves_both", False)
        self.assertFalse(state_both_closed["components"]["aerator_valve_1"])
        self.assertFalse(state_both_closed["components"]["aerator_valve_2"])

        # Re-entering maintenance mode must be idempotent and NOT overwrite the original snapshot
        piUtils.enter_maintenance_mode()

        # Exiting maintenance mode must revert EVERY component back to pre-maintenance state
        reverted = piUtils.exit_maintenance_mode()
        self.assertFalse(reverted["active"])
        self.assertEqual(
            reverted["components"],
            {
                "heater": True,
                "heating_valve": 0,
                "cooling_valve": 100,
                "peltiers": True,
                "aerator_valve_1": True,
                "aerator_valve_2": False,
                "bleed_valve": 50,
                "heating_pump": False,
                "cooling_pump": True,
                "mixing_fan": True,
            },
        )
        self.assertEqual(piUtils._dosvcounter, 1)
        self.assertEqual(piUtils.doBleedValvePercent, 50.0)
        self.assertTrue(piUtils.heaterActive)
        self.assertFalse(piUtils.heatingValveOpen)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertFalse(piUtils.heatingPumpActive)
        self.assertTrue(piUtils.coolingPumpActive)
        self.assertTrue(piUtils.mixerActive)

    def test_automated_controls_are_paused_during_maintenance_mode(self):
        piUtils.enter_maintenance_mode()
        piUtils.set_maintenance_component("heater", False)
        piUtils.set_maintenance_component("peltiers", False)
        piUtils.set_maintenance_component("aerator_valves_both", False)

        # Calling automated controls while in maintenance mode must be a complete no-op
        for _ in range(5):
            piUtils.applyTemperatureControl(35.0, 26.0, secondary_temp=30.0)
            piUtils.applyHeatingTankControl(20.0, 40.0)
            piUtils.applyDissolvedOxygenControl(2.0, 7.2)

        state = piUtils.get_maintenance_state()
        self.assertFalse(state["components"]["heater"])
        self.assertFalse(state["components"]["peltiers"])
        self.assertFalse(state["components"]["aerator_valve_1"])
        self.assertFalse(state["components"]["aerator_valve_2"])

    def test_rpi_gpio_actuation_and_reversion(self):
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step, \
             patch.object(piUtils, "_step_bleed_valve_motor") as mock_bleed_step:
            piUtils.enter_maintenance_mode()
            mock_gpio.output.reset_mock()
            mock_step.reset_mock()
            mock_bleed_step.reset_mock()

            # Heater OFF (Active-HIGH -> LOW)
            piUtils.set_maintenance_component("heater", False)
            mock_gpio.output.assert_any_call(piUtils.heatingSystemPin, mock_gpio.LOW)

            # Peltiers OFF (all 8 pins Active-LOW -> HIGH)
            piUtils.set_maintenance_component("peltiers", False)
            for pin in piUtils.PELTIER_PINS:
                mock_gpio.output.assert_any_call(pin, mock_gpio.HIGH)

            # Aerator valve 2 OPEN (Active-LOW -> LOW), valve 1 CLOSED (HIGH)
            piUtils.set_maintenance_component("aerator_valve_1", False)
            piUtils.set_maintenance_component("aerator_valve_2", True)
            mock_gpio.output.assert_any_call(piUtils.doSolenoidValve1, mock_gpio.HIGH)
            mock_gpio.output.assert_any_call(piUtils.doSolenoidValve2, mock_gpio.LOW)

            # Heating pump ON (Active-LOW -> LOW), cooling pump OFF (HIGH), mixing fan OFF (HIGH)
            piUtils.set_maintenance_component("heating_pump", True)
            piUtils.set_maintenance_component("cooling_pump", False)
            piUtils.set_maintenance_component("mixing_fan", False)
            mock_gpio.output.assert_any_call(piUtils.heatingPumpPin, mock_gpio.LOW)
            mock_gpio.output.assert_any_call(piUtils.coolingPumpPin, mock_gpio.HIGH)
            mock_gpio.output.assert_any_call(piUtils.mixerPin, mock_gpio.HIGH)

            # Heating valve OPEN (was CLOSED 0% -> steps CCW once; second 100% is no-op)
            piUtils.set_maintenance_component("heating_valve", 100)
            piUtils.set_maintenance_component("heating_valve", 100)
            self.assertEqual(mock_step.call_count, 1)
            mock_step.assert_called_with(
                piUtils.heatValveEnablePin,
                piUtils.heatValveDirPin,
                piUtils.heatValvePulPin,
                piUtils.CCW,
                piUtils.VALVE_STEP_AMOUNT,
            )

            # Bleed valve: starts at 50% (level 1) -> move to 100% (level 2): CCW 1 * STEPS_PER_POSITION;
            # second call to 100% is a no-op
            piUtils.set_maintenance_component("bleed_valve", 100)
            piUtils.set_maintenance_component("bleed_valve", 100)
            self.assertEqual(mock_bleed_step.call_count, 1)
            mock_bleed_step.assert_called_with(piUtils.CCW, 1 * piUtils.STEPS_PER_POSITION)

            # Exit maintenance mode -> steps heating valve back CW, steps bleed valve back CW to 50%,
            # does NOT step cooling valve (never moved), and restores all GPIO outputs to pre-maintenance state
            mock_gpio.output.reset_mock()
            mock_step.reset_mock()
            mock_bleed_step.reset_mock()
            piUtils.exit_maintenance_mode()

            self.assertEqual(mock_step.call_count, 1)
            mock_step.assert_called_with(
                piUtils.heatValveEnablePin,
                piUtils.heatValveDirPin,
                piUtils.heatValvePulPin,
                piUtils.CW,
                piUtils.VALVE_STEP_AMOUNT,
            )
            self.assertEqual(mock_bleed_step.call_count, 1)
            mock_bleed_step.assert_called_with(piUtils.CW, 1 * piUtils.STEPS_PER_POSITION)
            mock_gpio.output.assert_any_call(piUtils.heatingSystemPin, mock_gpio.HIGH)
            for pin in piUtils.PELTIER_PINS:
                mock_gpio.output.assert_any_call(pin, mock_gpio.LOW)
            mock_gpio.output.assert_any_call(piUtils.doSolenoidValve1, mock_gpio.LOW)
            mock_gpio.output.assert_any_call(piUtils.doSolenoidValve2, mock_gpio.HIGH)
            mock_gpio.output.assert_any_call(piUtils.heatingPumpPin, mock_gpio.HIGH)
            mock_gpio.output.assert_any_call(piUtils.coolingPumpPin, mock_gpio.LOW)
            mock_gpio.output.assert_any_call(piUtils.mixerPin, mock_gpio.LOW)

    def test_unknown_component_raises_value_error(self):
        piUtils.enter_maintenance_mode()
        with self.assertRaises(ValueError):
            piUtils.set_maintenance_component("flux_capacitor", True)

    def test_maintenance_cooling_valve_uses_114_steps_dir1_open_dir0_close(self):
        """Verify maintenance cooling valve closes with dir=0 and opens with dir=1, plus 90% closed multi-stage transitions."""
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
            piUtils.enter_maintenance_mode()

            # Close cooling valve (100 -> 0) -> dir=0, full travel steps
            piUtils.set_maintenance_component("cooling_valve", 0)
            mock_step.assert_called_with(
                piUtils.coolValveEnablePin,
                piUtils.coolValveDirPin,
                piUtils.coolValvePulPin,
                0,
                piUtils.COOL_VALVE_STEP_AMOUNT,
            )
            mock_sleep.assert_not_called()

            # Closed to 90% closed (0 -> 100 -> 1s stop -> 90) -> open fully, pause 1s, then close to 90%
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.set_maintenance_component("cooling_valve", 90)
            self.assertEqual(
                events,
                [
                    (
                        "step",
                        (
                            piUtils.coolValveEnablePin,
                            piUtils.coolValveDirPin,
                            piUtils.coolValvePulPin,
                            1,
                            piUtils.COOL_VALVE_STEP_AMOUNT,
                        ),
                    ),
                    ("sleep", 1.0),
                    (
                        "step",
                        (
                            piUtils.coolValveEnablePin,
                            piUtils.coolValveDirPin,
                            piUtils.coolValvePulPin,
                            0,
                            piUtils.COOL_VALVE_OPEN_TO_90_STEPS,
                        ),
                    ),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None

            # 90% (arrived via full open) to fully open (90 -> 100) -> dir=1 (open)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.set_maintenance_component("cooling_valve", 100)
            mock_step.assert_called_once_with(
                piUtils.coolValveEnablePin,
                piUtils.coolValveDirPin,
                piUtils.coolValvePulPin,
                1,
                piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS,
            )
            mock_sleep.assert_not_called()

            # Open to 90% closed (100 -> 90) -> dir=0 (close)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.set_maintenance_component("cooling_valve", 90)
            mock_step.assert_called_once_with(
                piUtils.coolValveEnablePin,
                piUtils.coolValveDirPin,
                piUtils.coolValvePulPin,
                0,
                piUtils.COOL_VALVE_OPEN_TO_90_STEPS,
            )
            mock_sleep.assert_not_called()

            # 90% (from open) to fully closed (90 -> 100 -> 1s stop -> 0) -> open fully, pause 1s, then close fully
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.set_maintenance_component("cooling_valve", 0)
            self.assertEqual(
                events,
                [
                    (
                        "step",
                        (
                            piUtils.coolValveEnablePin,
                            piUtils.coolValveDirPin,
                            piUtils.coolValvePulPin,
                            1,
                            piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS,
                        ),
                    ),
                    ("sleep", 1.0),
                    (
                        "step",
                        (
                            piUtils.coolValveEnablePin,
                            piUtils.coolValveDirPin,
                            piUtils.coolValvePulPin,
                            0,
                            piUtils.COOL_VALVE_STEP_AMOUNT,
                        ),
                    ),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None

            # 0 -> 90 (via full open) -> 0 : both transitions go via 100% with 1s stop
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.set_maintenance_component("cooling_valve", 90)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(
                        piUtils.coolValveEnablePin,
                        piUtils.coolValveDirPin,
                        piUtils.coolValvePulPin,
                        1,
                        piUtils.COOL_VALVE_STEP_AMOUNT,
                    ),
                    unittest.mock.call(
                        piUtils.coolValveEnablePin,
                        piUtils.coolValveDirPin,
                        piUtils.coolValvePulPin,
                        0,
                        piUtils.COOL_VALVE_OPEN_TO_90_STEPS,
                    ),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.set_maintenance_component("cooling_valve", 0)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(
                        piUtils.coolValveEnablePin,
                        piUtils.coolValveDirPin,
                        piUtils.coolValvePulPin,
                        1,
                        piUtils.COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS,
                    ),
                    unittest.mock.call(
                        piUtils.coolValveEnablePin,
                        piUtils.coolValveDirPin,
                        piUtils.coolValvePulPin,
                        0,
                        piUtils.COOL_VALVE_STEP_AMOUNT,
                    ),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)

            # Exit maintenance mode -> reverts cooling valve 0 -> 100 (dir=1, full travel steps)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.exit_maintenance_mode()
            mock_step.assert_called_once_with(
                piUtils.coolValveEnablePin,
                piUtils.coolValveDirPin,
                piUtils.coolValvePulPin,
                1,
                piUtils.COOL_VALVE_STEP_AMOUNT,
            )
            mock_sleep.assert_not_called()

    def test_maintenance_heating_valve_closes_via_full_open_from_90_percent(self):
        """Verify maintenance heating valve uses 1s multi-stage transitions via full open for both 90->0 and 0->90 (including exit revert)."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0
        piUtils.heatingValveOpen = False
        piUtils.heatingValvePosition = 0
        piUtils.heatingValve90Origin = None
        piUtils._last_synced_heating_valve_open = False

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step, \
             patch("app.api.piUtils.time.sleep") as mock_sleep:
            piUtils.enter_maintenance_mode()

            # 0 -> 100 -> 90 (from open) -> 0: must open fully, stop 1.0s, then close fully
            piUtils.set_maintenance_component("heating_valve", 100)
            piUtils.set_maintenance_component("heating_valve", 90)
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.set_maintenance_component("heating_valve", 0)
            self.assertEqual(
                events,
                [
                    (
                        "step",
                        (
                            piUtils.heatValveEnablePin,
                            piUtils.heatValveDirPin,
                            piUtils.heatValvePulPin,
                            piUtils.HEAT_VALVE_OPEN_DIR,
                            piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS,
                        ),
                    ),
                    ("sleep", 1.0),
                    (
                        "step",
                        (
                            piUtils.heatValveEnablePin,
                            piUtils.heatValveDirPin,
                            piUtils.heatValvePulPin,
                            piUtils.HEAT_VALVE_CLOSE_DIR,
                            piUtils.HEAT_VALVE_STEP_AMOUNT,
                        ),
                    ),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None

            # 0 -> 90: must open fully (0 -> 100), stop 1.0s, then move to 90% closed (100 -> 90)
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.set_maintenance_component("heating_valve", 90)
            self.assertEqual(
                events,
                [
                    (
                        "step",
                        (
                            piUtils.heatValveEnablePin,
                            piUtils.heatValveDirPin,
                            piUtils.heatValvePulPin,
                            piUtils.HEAT_VALVE_OPEN_DIR,
                            piUtils.HEAT_VALVE_STEP_AMOUNT,
                        ),
                    ),
                    ("sleep", 1.0),
                    (
                        "step",
                        (
                            piUtils.heatValveEnablePin,
                            piUtils.heatValveDirPin,
                            piUtils.heatValvePulPin,
                            piUtils.HEAT_VALVE_CLOSE_DIR,
                            piUtils.HEAT_VALVE_OPEN_TO_90_STEPS,
                        ),
                    ),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None

            # Exit maintenance mode reverting 90 -> 0:
            # must open fully (90 -> 100), stop 1.0s, then close fully (100 -> 0)
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            piUtils.exit_maintenance_mode()
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(
                        piUtils.heatValveEnablePin,
                        piUtils.heatValveDirPin,
                        piUtils.heatValvePulPin,
                        piUtils.HEAT_VALVE_OPEN_DIR,
                        piUtils.HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS,
                    ),
                    unittest.mock.call(
                        piUtils.heatValveEnablePin,
                        piUtils.heatValveDirPin,
                        piUtils.heatValvePulPin,
                        piUtils.HEAT_VALVE_CLOSE_DIR,
                        piUtils.HEAT_VALVE_STEP_AMOUNT,
                    ),
                ],
            )
            mock_sleep.assert_called_once_with(1.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertIsNone(piUtils.heatingValve90Origin)

            # Enter maintenance from 90%, move to 0%, then exit maintenance reverting 0 -> 90:
            # must open fully (0 -> 100), stop 1.0s, then move to 90% closed (100 -> 90)
            piUtils.heatingValvePosition = 90
            piUtils.heatingValve90Origin = "open"
            piUtils.heatingValveOpen = False
            piUtils._last_synced_heating_valve_open = False
            piUtils.enter_maintenance_mode()
            piUtils.set_maintenance_component("heating_valve", 0)
            events = []
            mock_step.reset_mock()
            mock_sleep.reset_mock()
            mock_step.side_effect = lambda *args: events.append(("step", args))
            mock_sleep.side_effect = lambda secs: events.append(("sleep", secs))
            piUtils.exit_maintenance_mode()
            self.assertEqual(
                events,
                [
                    (
                        "step",
                        (
                            piUtils.heatValveEnablePin,
                            piUtils.heatValveDirPin,
                            piUtils.heatValvePulPin,
                            piUtils.HEAT_VALVE_OPEN_DIR,
                            piUtils.HEAT_VALVE_STEP_AMOUNT,
                        ),
                    ),
                    ("sleep", 1.0),
                    (
                        "step",
                        (
                            piUtils.heatValveEnablePin,
                            piUtils.heatValveDirPin,
                            piUtils.heatValvePulPin,
                            piUtils.HEAT_VALVE_CLOSE_DIR,
                            piUtils.HEAT_VALVE_OPEN_TO_90_STEPS,
                        ),
                    ),
                ],
            )
            mock_step.side_effect = None
            mock_sleep.side_effect = None
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.heatingValve90Origin, "open")

    def test_bleed_valve_uses_absolute_target_positions_not_relative_stacking(self):
        """
        Starting at 0%, pressing 50 then 100 must move by delta (0->50 = +1 pos, 50->100 = +1 pos)
        for a total of 2 positions (100% / 600 steps), NOT stacking 1 + 2 = 3 positions.
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0
        piUtils.doBleedValvePercent = 0.0

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_bleed_valve_motor") as mock_bleed_step:
            piUtils.enter_maintenance_mode()
            self.assertEqual(piUtils.get_maintenance_state()["components"]["bleed_valve"], 0)

            # 0% (level 0) -> 50% (level 1): moves +1 position (300 steps CCW)
            piUtils.set_maintenance_component("bleed_valve", 50)
            mock_bleed_step.assert_called_once_with(piUtils.CCW, 1 * piUtils.STEPS_PER_POSITION)
            self.assertEqual(piUtils.get_maintenance_state()["components"]["bleed_valve"], 50)

            # 50% (level 1) -> 100% (level 2): moves ONLY +1 position (300 steps CCW), NOT +2 (600 steps)
            mock_bleed_step.reset_mock()
            piUtils.set_maintenance_component("bleed_valve", 100)
            mock_bleed_step.assert_called_once_with(piUtils.CCW, 1 * piUtils.STEPS_PER_POSITION)
            self.assertEqual(piUtils.get_maintenance_state()["components"]["bleed_valve"], 100)

            # Pressing 100% again is a no-op (0 steps)
            mock_bleed_step.reset_mock()
            piUtils.set_maintenance_component("bleed_valve", 100)
            mock_bleed_step.assert_not_called()

            # 100% (level 2) -> 50% (level 1): moves -1 position (300 steps CW)
            piUtils.set_maintenance_component("bleed_valve", 50)
            mock_bleed_step.assert_called_once_with(piUtils.CW, 1 * piUtils.STEPS_PER_POSITION)

            # Exit maintenance mode: reverts 50% (level 1) -> 0% (level 0): moves -1 position (300 steps CW)
            mock_bleed_step.reset_mock()
            piUtils.exit_maintenance_mode()
            mock_bleed_step.assert_called_once_with(piUtils.CW, 1 * piUtils.STEPS_PER_POSITION)
            self.assertEqual(piUtils.doBleedValvePercent, 0.0)


class TestMaintenanceModeAPIAndUI(unittest.TestCase):
    def setUp(self):
        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()

    def test_maintenance_api_lifecycle(self):
        # Initial state is inactive
        res = self.client.get("/api/maintenance")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertFalse(data["active"])
        self.assertIn("components", data)

        # Component control before enabling maintenance mode returns 409
        res_conflict = self.client.post(
            "/api/maintenance/component",
            json={"component": "heater", "state": True},
        )
        self.assertEqual(res_conflict.status_code, 409)

        # Enable maintenance mode
        res_on = self.client.post("/api/maintenance/mode", json={"active": True})
        self.assertEqual(res_on.status_code, 200)
        self.assertTrue(res_on.get_json()["active"])

        # Toggle components via API
        res_heater = self.client.post(
            "/api/maintenance/component",
            json={"component": "heater", "state": True},
        )
        self.assertEqual(res_heater.status_code, 200)
        self.assertTrue(res_heater.get_json()["components"]["heater"])

        res_both = self.client.post(
            "/api/maintenance/component",
            json={"component": "aerator_valves_both", "state": False},
        )
        self.assertEqual(res_both.status_code, 200)
        self.assertFalse(res_both.get_json()["components"]["aerator_valve_1"])
        self.assertFalse(res_both.get_json()["components"]["aerator_valve_2"])

        # Set heating & cooling valves via API (0, 90, 100)
        for valve_name in ("heating_valve", "cooling_valve"):
            for opening in (0, 90, 100):
                res_valve = self.client.post(
                    "/api/maintenance/component",
                    json={"component": valve_name, "state": opening},
                )
                self.assertEqual(res_valve.status_code, 200)
                self.assertEqual(res_valve.get_json()["components"][valve_name], opening)

            res_valve_bad = self.client.post(
                "/api/maintenance/component",
                json={"component": valve_name, "state": 50},
            )
            self.assertEqual(res_valve_bad.status_code, 400)

            res_valve_bool = self.client.post(
                "/api/maintenance/component",
                json={"component": valve_name, "state": True},
            )
            self.assertEqual(res_valve_bool.status_code, 400)

        # Set bleed valve opening via API (0, 50, 100)
        for opening in (0, 50, 100):
            res_bleed = self.client.post(
                "/api/maintenance/component",
                json={"component": "bleed_valve", "state": opening},
            )
            self.assertEqual(res_bleed.status_code, 200)
            self.assertEqual(res_bleed.get_json()["components"]["bleed_valve"], opening)

        # Invalid bleed valve openings (including legacy 33/66) return 400
        for bad_opening in (33, 66):
            res_bleed_bad = self.client.post(
                "/api/maintenance/component",
                json={"component": "bleed_valve", "state": bad_opening},
            )
            self.assertEqual(res_bleed_bad.status_code, 400)

        # Unknown component returns 400
        res_bad = self.client.post(
            "/api/maintenance/component",
            json={"component": "invalid_part", "state": True},
        )
        self.assertEqual(res_bad.status_code, 400)

        # Exit maintenance mode reverts states
        res_off = self.client.post("/api/maintenance/mode", json={"active": False})
        self.assertEqual(res_off.status_code, 200)
        self.assertFalse(res_off.get_json()["active"])

    def test_maintenance_ui_elements_present_on_home(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        expected_tokens = [
            'id="open-maintenance-btn"',
            'id="maintenance-modal-overlay"',
            'id="maintenance-mode-toggle-btn"',
            'id="maintenance-startup-refill-notice"',
            'id="maintenance-exit-confirm-overlay"',
            'id="maintenance-exit-confirm-cancel-btn"',
            'id="maintenance-exit-confirm-proceed-btn"',
            'data-maint-component="heater"',
            'data-maint-card="heating_valve"',
            'id="maint-status-heating_valve"',
            'data-maint-valve="heating_valve" data-maint-valve-value="0"',
            'data-maint-valve="heating_valve" data-maint-valve-value="90"',
            'data-maint-valve="heating_valve" data-maint-valve-value="100"',
            'data-maint-card="cooling_valve"',
            'id="maint-status-cooling_valve"',
            'data-maint-valve="cooling_valve" data-maint-valve-value="0"',
            'data-maint-valve="cooling_valve" data-maint-valve-value="90"',
            'data-maint-valve="cooling_valve" data-maint-valve-value="100"',
            'data-maint-component="peltiers"',
            'data-maint-component="heating_pump"',
            'data-maint-component="cooling_pump"',
            'data-maint-component="mixing_fan"',
            'data-maint-component="aerator_valve_1"',
            'data-maint-component="aerator_valve_2"',
            'data-maint-card="bleed_valve"',
            'id="maint-status-bleed_valve"',
            'data-maint-bleed-value="0"',
            'data-maint-bleed-value="50"',
            'data-maint-bleed-value="100"',
            "Normal Mode Active",
            "js/maintenance.js",
        ]
        for token in expected_tokens:
            self.assertIn(token, html, f"Missing expected UI element: {token}")

        self.assertNotIn('data-maint-bleed-value="33"', html)
        self.assertNotIn('data-maint-bleed-value="66"', html)
        self.assertNotIn('id="maintenance-mode-badge"', html)
        self.assertNotIn('id="maintenance-feedback"', html)
        self.assertNotIn('id="maintenance-banner-desc"', html)


if __name__ == "__main__":
    unittest.main()
