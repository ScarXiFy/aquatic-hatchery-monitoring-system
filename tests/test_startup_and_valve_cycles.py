import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.config import Config
import app.api.piUtils as piUtils
import app.api.routes as routes


class TestStartupAndValveCycles(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_startup_valves.db"

        class TestConfig(Config):
            TESTING = True
            DATABASE = str(self.db_path)

        self.app = create_app(TestConfig)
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
        self.tmpdir.cleanup()

    def wait_for(self, condition, timeout=1.0, interval=0.01):
        start = time.time()
        while time.time() - start < timeout:
            if condition():
                return True
            time.sleep(interval)
        return condition()

    # -------------------------------------------------------------------------
    # 1. BINARY VALVE STEP TABLES (HEATING & COOLING: 0% / 100% ONLY)
    # -------------------------------------------------------------------------
    def test_exact_heating_valve_step_counts_binary_transitions(self):
        """
        Verify heating valve binary step counts (0% <-> 100% only; 90% removed):
        - open <-> closed : HEAT_VALVE_STEP_AMOUNT (180)
        - open dir: HEAT_VALVE_OPEN_DIR, close dir: HEAT_VALVE_CLOSE_DIR
        - 90% position raises ValueError
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        piUtils.heatingValveOpen = True
        piUtils.heatingValvePosition = 100
        piUtils._last_synced_heating_valve_open = True

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step:

            # 90% is removed -> ValueError
            with self.assertRaises(ValueError):
                piUtils.setHeatingValvePosition(90)
            mock_step.assert_not_called()

            # 100 -> 0 : close
            piUtils.setHeatingValvePosition(0)
            mock_step.assert_called_once_with(
                6, 13, 19, piUtils.HEAT_VALVE_CLOSE_DIR, piUtils.HEAT_VALVE_STEP_AMOUNT
            )
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertFalse(piUtils.heatingValveOpen)

            # 0 -> 0 : no-op
            mock_step.reset_mock()
            piUtils.setHeatingValvePosition(0)
            mock_step.assert_not_called()

            # 0 -> 100 : open
            piUtils.setHeatingValvePosition(100)
            mock_step.assert_called_once_with(
                6, 13, 19, piUtils.HEAT_VALVE_OPEN_DIR, piUtils.HEAT_VALVE_STEP_AMOUNT
            )
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertTrue(piUtils.heatingValveOpen)

    def test_exact_cooling_valve_step_counts_binary_transitions(self):
        """
        Verify cooling valve binary step counts (0% <-> 100% only; 90% removed):
        - open <-> closed : COOL_VALVE_STEP_AMOUNT (180)
        - open dir: COOL_VALVE_OPEN_DIR, close dir: COOL_VALVE_CLOSE_DIR
        - 90% position raises ValueError
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        piUtils.coolingValveOpen = True
        piUtils.coolingValvePosition = 100
        piUtils._last_synced_cooling_valve_open = True

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step:

            # 90% is removed -> ValueError
            with self.assertRaises(ValueError):
                piUtils.setCoolingValvePosition(90)
            mock_step.assert_not_called()

            # 100 -> 0 : close
            piUtils.setCoolingValvePosition(0)
            mock_step.assert_called_once_with(
                25, 24, 23, piUtils.COOL_VALVE_CLOSE_DIR, piUtils.COOL_VALVE_STEP_AMOUNT
            )
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils.coolingValveOpen)

            # 0 -> 100 : open
            mock_step.reset_mock()
            piUtils.setCoolingValvePosition(100)
            mock_step.assert_called_once_with(
                25, 24, 23, piUtils.COOL_VALVE_OPEN_DIR, piUtils.COOL_VALVE_STEP_AMOUNT
            )
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertTrue(piUtils.coolingValveOpen)

    def test_automated_heating_setpoint_cooling_switch_exact_steps(self):
        """
        Verify exact binary step sequence during automated control:
        1. Cold room triggers heating -> heat 0->100, cool stays 0.
        2. Main tank reaches setpoint (26.0C) -> switches to cooling valve continuously: heat 100->0, cool 0->100.
        3. Hot room triggers cooling -> stays cool 100, heat 0.
        4. Main tank reaches setpoint - 0.5 (25.5C) -> switches to heating valve continuously: cool 100->0, heat 0->100.
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        piUtils.heatingValveOpen = False
        piUtils.heatingValvePosition = 0
        piUtils._last_synced_heating_valve_open = False
        piUtils.coolingValveOpen = False
        piUtils.coolingValvePosition = 0
        piUtils._last_synced_cooling_valve_open = False
        piUtils.reset_temperature_control_state()

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio), \
             patch.object(piUtils, "_step_valve_motor") as mock_step:

            # 1. Cold room (23.0C) triggers heating after 3 readings
            # (readings 1 & 2 default to cooling valve open while waiting, reading 3 switches to heating valve)
            for _ in range(3):
                piUtils.applyTemperatureControl(24.0, 26.0, tolerance=0.5, room_temp=23.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertEqual(
                mock_step.call_args_list[-2:],
                [
                    unittest.mock.call(25, 24, 23, piUtils.COOL_VALVE_CLOSE_DIR, piUtils.COOL_VALVE_STEP_AMOUNT),
                    unittest.mock.call(6, 13, 19, piUtils.HEAT_VALVE_OPEN_DIR, piUtils.HEAT_VALVE_STEP_AMOUNT),
                ],
            )

            # 2. Main tank reaches cooling trigger (26.5C with tolerance=0.5) -> switches to cooling valve continuously (heat 100->0, cool 0->100)
            mock_step.reset_mock()
            piUtils.applyTemperatureControl(26.5, 26.0, tolerance=0.5, room_temp=23.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(6, 13, 19, piUtils.HEAT_VALVE_CLOSE_DIR, piUtils.HEAT_VALVE_STEP_AMOUNT),
                    unittest.mock.call(25, 24, 23, piUtils.COOL_VALVE_OPEN_DIR, piUtils.COOL_VALVE_STEP_AMOUNT),
                ],
            )

            # 3. Room warms up (29.0C) -> cooling system activates; cooling valve already 100%, no extra steps
            mock_step.reset_mock()
            for _ in range(3):
                piUtils.applyTemperatureControl(27.0, 26.0, tolerance=0.5, room_temp=29.0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            mock_step.assert_not_called()

            # 4. Main tank reaches -0.5C from setpoint (25.5C) -> switches to heating valve continuously (cool 100->0, heat 0->100)
            mock_step.reset_mock()
            piUtils.applyTemperatureControl(25.5, 26.0, tolerance=0.5, room_temp=29.0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(
                mock_step.call_args_list,
                [
                    unittest.mock.call(25, 24, 23, piUtils.COOL_VALVE_CLOSE_DIR, piUtils.COOL_VALVE_STEP_AMOUNT),
                    unittest.mock.call(6, 13, 19, piUtils.HEAT_VALVE_OPEN_DIR, piUtils.HEAT_VALVE_STEP_AMOUNT),
                ],
            )

    # -------------------------------------------------------------------------
    # 2. INITIAL STARTUP SEQUENCE & CONDITIONAL HEATING TANK ADJUSTMENT
    # -------------------------------------------------------------------------
    def test_initial_startup_gates_main_tank_on_heating_tank_when_heating_required(self):
        """
        Verify complete initial startup lifecycle when heating is required:
        1. Both valves close (0%), pumps OFF, cooling peltiers ON (ALWAYS ON).
        2. Heater activates after 3 consecutive readings < min(38.0, main_sp + 6.0) (32.0C for 26.0C).
        3. Heating valve MUST remain CLOSED (0%) until heating tank reaches >= 32.0C for 3 readings.
        4. Once heating tank reaches >= 32.0C, heating valve opens (100%, cooling 0%, heater OFF).
        5. Once main tank reaches setpoint (26.0C), switches to cooling valve continuously (cooling=100%, heating=0%).
        6. Once DO also reaches setpoint, startup enters STARTUP_PHASE_RUNNING.
        """
        try:
            piUtils.coolingValveOpen = True
            piUtils.coolingValvePosition = 100
            piUtils._last_synced_cooling_valve_open = True
            piUtils.heatingValveOpen = False
            piUtils.heatingValvePosition = 0
            piUtils._last_synced_heating_valve_open = False
            piUtils.heatingPump(True)
            piUtils.coolingPump(True)

            piUtils.begin_initial_startup(self.app)

            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertTrue(piUtils.is_startup_adjusting())
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)
            self.assertFalse(piUtils.heaterActive)
            self.assertTrue(piUtils.peltiersActive)
            self.assertTrue(piUtils._peltiers_always_on)

            # Heating tank adjusts first (3 consecutive low readings < 32.0C turn heater ON)
            for _ in range(2):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    room_temp=22.0,
                    heating_tank_temp=28.0,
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
                room_temp=22.0,
                heating_tank_temp=28.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertTrue(piUtils.heaterActive)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)

            # Reaching 32.0C (main_sp + 6.0): heater turns OFF immediately!
            for temp_reading in (32.0, 32.2):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    room_temp=22.0,
                    heating_tank_temp=temp_reading,
                    do_level=6.0,
                    do_setpoint=7.2,
                )
                self.assertFalse(piUtils.heaterActive)
                self.assertFalse(piUtils._startup_heating_tank_ready)
                self.assertEqual(piUtils.heatingValvePosition, 0)
                self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)

            # 3rd consecutive reading >= 32.0C -> enters MAIN_ADJUST!
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=32.5,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

            # Main tank needs heating (3 readings -> opens heating valve 100%, cooling valve 0%)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    room_temp=22.0,
                    heating_tank_temp=33.0,
                    do_level=6.0,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertTrue(piUtils.peltiersActive)

            # Main tank reaches setpoint (26.0C) while DO is still low (6.0 vs 7.2):
            # Main temp is ready, but heating valve stays OPEN until 26.2C (setpoint + 0.2C)
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=33.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertTrue(piUtils._startup_main_temp_ready)
            self.assertFalse(piUtils._startup_do_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertTrue(piUtils.peltiersActive)

            # Once main tank reaches 26.2C (setpoint + 0.2C) -> switches to cooling valve continuously
            piUtils.run_automated_control_cycle(
                temperature=26.2,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=33.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 100)

            routes.update_adjusting_state_for_reading(
                {"temperature": 26.0, "room_temperature": 22.0, "heating_tank_temperature": 33.0, "dissolved_oxygen": 6.0},
                {"temperature_setpoint": 26.0, "dissolved_oxygen_setpoint": 7.2},
            )
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
            self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

            # Now DO reaches setpoint (7.2) -> ALL parameters adjusted -> enters RUNNING!
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=33.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertTrue(piUtils._startup_do_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_RUNNING)
            self.assertFalse(piUtils.is_startup_adjusting())
            self.assertTrue(piUtils.peltiersActive)
        finally:
            piUtils.cancel_pump_timers()

    def test_initial_startup_cooling_skips_heating_tank_adjust_immediately(self):
        """
        If initial settings require cooling (main >= setpoint - 0.5, room >= setpoint + 0.2)
        and heating tank is already >= setpoint, startup skips straight to MAIN_ADJUST and
        opens cooling valve without turning on the immersion heater.
        """
        try:
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertTrue(piUtils.peltiersActive)

            # Main tank & room are hot (31C / 30C vs 26C setpoint), heating tank is already >= setpoint (26.5C)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=31.0,
                    temp_setpoint=26.0,
                    room_temp=30.0,
                    heating_tank_temp=26.5,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertFalse(piUtils.heaterActive)
            self.assertTrue(piUtils.peltiersActive)
        finally:
            piUtils.cancel_pump_timers()

    # -------------------------------------------------------------------------
    # 3. 50s VALVE-OPEN -> CLOSE -> 90s REFILL -> REOPEN REPEAT & OPPOSITE-VALVE SWITCH
    # -------------------------------------------------------------------------
    def test_valve_open_50s_refill_cycle_repeats_and_switches_opposite_valve_cleanly(self):
        """
        Verify:
        - Valve opens (100%), stays open for VALVE_OPEN_MAX_DURATION (50s -> 0.06s in test),
        - Closes (0%), turns on pump for PUMP_REFILL_DURATION (90s -> 0.08s in test),
        - Turns off pump, reopens valve (100%) and REPEATS the cycle!
        - If main tank reaches setpoint DURING refill, once refill completes it switches cleanly
          to opening the opposite (cooling) valve continuously (with its own 50s/90s refill cycle).
        """
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.06
        piUtils.PUMP_REFILL_DURATION = 0.08
        try:
            for _ in range(3):
                piUtils.applyTemperatureControl(23.0, 26.0, tolerance=0.5, room_temp=22.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertFalse(piUtils.heatingPumpActive)

            # Cycle 1: 50s timeout -> closes heating valve (0%) and turns heating pump ON
            self.assertTrue(self.wait_for(lambda: piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # Control ticks during refill must keep heating valve closed
            piUtils.applyTemperatureControl(23.0, 26.0, tolerance=0.5, room_temp=22.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertTrue(piUtils.heatingPumpActive)

            # Cycle 1 refill finishes -> pump turns OFF and heating valve reopens (100%)
            self.assertTrue(self.wait_for(lambda: not piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 100)

            # Cycle 2: Repeats automatically -> closes valve & starts pump again!
            self.assertTrue(self.wait_for(lambda: piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # Reach cooling trigger (26.5C with tolerance=0.5) DURING Cycle 2 refill -> switches to cooling valve continuously
            piUtils.applyTemperatureControl(26.5, 26.0, tolerance=0.5, room_temp=22.0)
            self.assertEqual(piUtils._active_open_valve, "cooling")
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertTrue(self.wait_for(lambda: not piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 0)
            # Cooling valve also runs its own 50s/90s refill cycle while continuously open
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertTrue(self.wait_for(lambda: not piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 100)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill

    # -------------------------------------------------------------------------
    # 4. 3-READING HEATER ACTIVATION & IMMEDIATE CUTOFF
    # -------------------------------------------------------------------------
    def test_heater_immediate_off_and_3_reading_on_during_regulation(self):
        """During regulation (when heating system active and heating valve closed), heater turns OFF immediately at >= min(38, sp+6) and waits for 3 readings < cutoff to turn ON."""
        piUtils._active_thermal_system = "heating"
        piUtils.heatingValvePosition = 0
        piUtils.heatingValveOpen = False

        # main_sp=26.0 -> cutoff=32.0C; 3 readings < 32.0C turn heater ON
        for _ in range(3):
            piUtils.applyHeatingTankControl(30.0, main_temp_setpoint=26.0)
        self.assertTrue(piUtils.heaterActive)

        # 1st reading >= 32.0C -> turns OFF immediately
        piUtils.applyHeatingTankControl(32.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)

        # Maintaining: stays OFF at 32.0C and 35.0C
        for temp in (32.0, 35.0):
            piUtils.applyHeatingTankControl(temp, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)

        # Drops below 32.0C -> waits for 3 consecutive readings; fluctuation resets counter
        piUtils.applyHeatingTankControl(31.5, main_temp_setpoint=26.0)
        piUtils.applyHeatingTankControl(31.4, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(32.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_low, 0)

        for _ in range(2):
            piUtils.applyHeatingTankControl(31.5, main_temp_setpoint=26.0)
            self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(31.5, main_temp_setpoint=26.0)
        self.assertTrue(piUtils.heaterActive)

        # Hard 38C cutoff also disables immediately even for high main setpoint (34+6=40 -> capped at 38)
        piUtils.applyHeatingTankControl(38.0, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)

    # -------------------------------------------------------------------------
    # 4b. DO ADJUSTMENT DURING HEATING TANK WARMUP
    # -------------------------------------------------------------------------
    def test_do_adjusts_even_while_heating_tank_has_not_finished_adjusting(self):
        """
        Dissolved oxygen control must run immediately during startup while
        the heating tank temperature is still adjusting, even though heating/cooling valves
        remain closed until the heating tank reaches its derived target.
        """
        try:
            piUtils.setDoSolenoidValveCount(0)
            piUtils.doBleedValve(100.0)
            piUtils._last_do_trig_time = 0.0

            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)

            # Low DO (6.0 vs 7.2) while heating tank is warming up (cold room 22C, main_sp 26C -> target 32C)
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=25.0,
                do_level=6.0,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils._dosvcounter, 1)
            self.assertAlmostEqual(piUtils.doBleedValvePercent, 50.0, places=1)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)

            piUtils._last_do_trig_time = 0.0
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=28.0,
                do_level=6.5,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils._dosvcounter, 2)
            self.assertAlmostEqual(piUtils.doBleedValvePercent, 0.0, places=1)
            self.assertFalse(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # DO reaches setpoint (7.2) while heating tank is STILL adjusting (30C < 32C)
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=30.0,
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

    def test_adjusting_setpoint_during_initial_startup_keeps_valves_closed_when_heating_required(self):
        """
        During initial startup heating tank adjustment when heating is required,
        adjusting the main temperature setpoint via API keeps valves closed and allows
        the heater to activate after 3 consecutive low readings below min(38, main_sp + 6).
        """
        try:
            client = self.app.test_client()
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)
            self.assertFalse(piUtils.heaterActive)
            self.assertTrue(piUtils.peltiersActive)

            res = client.post("/api/controls/sliders", json={"temperature_setpoint": 28.0})
            self.assertEqual(res.status_code, 200)

            # Cold room (22C) and cold heating tank (25C < 34C) -> heater turns on, valves stay closed
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=28.0,
                    room_temp=22.0,
                    heating_tank_temp=25.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertTrue(piUtils.heaterActive)
            self.assertTrue(piUtils.peltiersActive)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
        finally:
            piUtils.cancel_pump_timers()

    # -------------------------------------------------------------------------
    # 5. MAINTENANCE MODE JS BINARY VALVE CONTROLS
    # -------------------------------------------------------------------------
    def test_maintenance_js_renders_and_sends_binary_heating_cooling_valve_states(self):
        """Verify maintenance.js renders Fully Closed/Fully Open valve pills (no 90% Slow Flow) and sends numeric 0/100 payloads."""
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
const heatBtns = [0, 100].map((v) => makeBtn({ "data-maint-valve": "heating_valve", "data-maint-valve-value": String(v) }));
const coolBtns = [0, 100].map((v) => makeBtn({ "data-maint-valve": "cooling_valve", "data-maint-valve-value": String(v) }));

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
  components: { heating_valve: 0, cooling_valve: 100, bleed_valve: 0 },
});
assert.strictEqual(heatPill.textContent, "Closed");
assert.strictEqual(heatBtns[0].getAttribute("aria-pressed"), "true");
assert.strictEqual(coolPill.textContent, "Open");
assert.strictEqual(coolBtns[1].getAttribute("aria-pressed"), "true");

// Click cooling valve Fully Closed (0) button -> sends numeric 0
coolBtns[0].click();
setTimeout(() => {
  assert.strictEqual(posted.length, 1);
  assert.strictEqual(posted[0].url, "/api/maintenance/component");
  assert.strictEqual(posted[0].body.component, "cooling_valve");
  assert.strictEqual(posted[0].body.state, 0);
  assert.strictEqual(typeof posted[0].body.state, "number");
  console.log("MAINTENANCE_JS_VALVE_BINARY_PASSED");
}, 20);
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(maint_js_path)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed: {proc.stderr}\n{proc.stdout}")
        self.assertIn("MAINTENANCE_JS_VALVE_BINARY_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
