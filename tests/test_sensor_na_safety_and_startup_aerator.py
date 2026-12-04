import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app
from app.config import Config
import app.api.piUtils as piUtils
import app.sensors.simulator as simulator


class TestSensorNASafetyAndStartupAerator(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_hatchery.db"

        class TestConfig(Config):
            TESTING = True
            DATABASE = str(self.db_path)

        self.app = create_app(TestConfig)
        self.app_context = self.app.app_context()
        self.app_context.push()
        self.client = self.app.test_client()

        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()
        piUtils.heatingValveOpen = False
        piUtils.heatingValvePosition = 0
        piUtils.heatingValve90Origin = None
        piUtils._last_synced_heating_valve_open = False
        piUtils.coolingValveOpen = False
        piUtils.coolingValvePosition = 0
        piUtils.coolingValve90Origin = None
        piUtils._last_synced_cooling_valve_open = False
        piUtils.heatingTankSetpoint = 40.0

    def tearDown(self):
        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()
        self.app_context.pop()
        self.tmpdir.cleanup()

    # -------------------------------------------------------------------------
    # 1. HEATING TANK SENSOR 3 CONSECUTIVE N/A -> HEATER LOCKOUT
    # -------------------------------------------------------------------------
    def test_heating_tank_3_consecutive_na_locks_out_heater_until_detected(self):
        # Turn heater ON first via 3 valid low readings
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=30.0, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)
        self.assertFalse(piUtils.is_heating_tank_sensor_locked_out())

        # Reading 1 & 2 of N/A: heater turns OFF immediately, lockout not latched until 3rd N/A
        piUtils.applyHeatingTankControl(heating_tank_temp=None, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_na, 1)
        self.assertFalse(piUtils.is_heating_tank_sensor_locked_out())

        piUtils.applyHeatingTankControl(heating_tank_temp=85.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_na, 2)
        self.assertFalse(piUtils.is_heating_tank_sensor_locked_out())

        # Reading 3 of N/A: lockout latches
        piUtils.applyHeatingTankControl(heating_tank_temp="N/A", setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_na, 3)
        self.assertTrue(piUtils.is_heating_tank_sensor_locked_out())

        # While locked out, NO path can enable the heater (dummy or RPi relay)
        piUtils._set_heater_relay(True)
        self.assertFalse(piUtils.heaterActive)

        piUtils._setDummyHeaterRelay(True)
        self.assertFalse(piUtils.heaterActive)

        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0
        with patch.object(piUtils, "isRpiPresent", True), patch.object(piUtils, "GPIO", mock_gpio):
            piUtils._setRpiHeaterRelay(True)
            self.assertFalse(piUtils.heaterActive)
            mock_gpio.output.assert_called_with(piUtils.heatingSystemPin, mock_gpio.LOW)

        # Updating setpoint or running more N/A control ticks must NOT unlock or enable heater
        piUtils.set_heating_tank_setpoint(40.0)
        self.assertTrue(piUtils.is_heating_tank_sensor_locked_out())
        for _ in range(5):
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                secondary_temp=26.0,
                heating_tank_temp=None,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertTrue(piUtils.is_heating_tank_sensor_locked_out())

        # Entering and exiting maintenance mode while locked out must keep heater OFF on exit
        piUtils.enter_maintenance_mode()
        piUtils.set_maintenance_component("heater", True)
        piUtils.exit_maintenance_mode()
        self.assertFalse(piUtils.heaterActive)
        self.assertTrue(piUtils.is_heating_tank_sensor_locked_out())

        # Sensor detected again: valid low reading 1 & 2 still keep heater OFF (needs 3 valid low readings)
        piUtils.applyHeatingTankControl(heating_tank_temp=30.0, setpoint=40.0)
        self.assertFalse(piUtils.is_heating_tank_sensor_locked_out())
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(heating_tank_temp=30.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)

        # 3rd consecutive valid low reading safely re-enables heater
        piUtils.applyHeatingTankControl(heating_tank_temp=30.0, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)

    def test_heating_tank_na_during_priming_locks_out_heater_before_warmup(self):
        orig_startup = piUtils.STARTUP_PUMP_DURATION
        piUtils.STARTUP_PUMP_DURATION = 5.0
        try:
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_PRIMING)

            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=26.0,
                    temp_setpoint=26.0,
                    secondary_temp=26.0,
                    heating_tank_temp=None,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertTrue(piUtils.is_heating_tank_sensor_locked_out())
            self.assertFalse(piUtils.heaterActive)

            # Finish priming -> heater must remain locked out and OFF
            piUtils._finish_startup_priming()
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            piUtils._set_heater_relay(True)
            self.assertFalse(piUtils.heaterActive)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.STARTUP_PUMP_DURATION = orig_startup

    # -------------------------------------------------------------------------
    # 2. MAIN TANK SENSOR 3 CONSECUTIVE N/A -> NO SIMULATED FALLBACK & CLOSE VALVES
    # -------------------------------------------------------------------------
    def test_main_tank_3_consecutive_na_closes_open_heating_and_cooling_valves_and_cancels_timers(self):
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.25
        piUtils.PUMP_REFILL_DURATION = 0.25
        try:
            # Trigger active cooling -> cooling valve OPEN (100%), heating valve CLOSED (0%), timer active
            piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=29.0,
                    temp_setpoint=26.0,
                    secondary_temp=28.0,
                    heating_tank_temp=40.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertIsNotNone(piUtils._valve_open_timer)

            # 1st & 2nd N/A readings: debounced, valves remain open
            for expected_count in (1, 2):
                piUtils.run_automated_control_cycle(
                    temperature=None,
                    temp_setpoint=26.0,
                    secondary_temp=None,
                    heating_tank_temp=40.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                self.assertEqual(piUtils._main_temp_consecutive_na, expected_count)
                self.assertFalse(piUtils.is_main_temp_sensor_locked_out())
                self.assertEqual(piUtils.coolingValvePosition, 100)

            # Valid reading before 3rd N/A resets counter without closing valves
            piUtils.run_automated_control_cycle(
                temperature=29.0,
                temp_setpoint=26.0,
                secondary_temp=28.0,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertEqual(piUtils._main_temp_consecutive_na, 0)
            self.assertEqual(piUtils.coolingValvePosition, 100)

            # Now 3 consecutive N/A readings -> closes BOTH heating and cooling valves (0%) & cancels timers
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=None,
                    temp_setpoint=26.0,
                    secondary_temp=None,
                    heating_tank_temp=40.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertTrue(piUtils.is_main_temp_sensor_locked_out())
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils.heatingValveOpen)
            self.assertFalse(piUtils.coolingValveOpen)
            self.assertFalse(piUtils.heatingSystemActive)
            self.assertFalse(piUtils.coolingSystemActive)
            self.assertIsNone(piUtils._valve_open_timer)
            self.assertIsNone(piUtils._valve_refill_timer)
            self.assertIsNone(piUtils._valve_90_wait_timer)
            self.assertIsNone(piUtils._valve_90_pump_stop_timer)

            # Also test from stable 90%-closed state -> 3 consecutive N/A readings close both valves to 0%
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                secondary_temp=26.0,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertFalse(piUtils.is_main_temp_sensor_locked_out())
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)

            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=85.0,
                    temp_setpoint=26.0,
                    secondary_temp=None,
                    heating_tank_temp=40.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertTrue(piUtils.is_main_temp_sensor_locked_out())
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertIsNone(piUtils._valve_90_wait_timer)
            self.assertIsNone(piUtils._valve_90_pump_stop_timer)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill

    def test_rpi_main_tank_sensor_na_never_falls_back_to_simulated_readings(self):
        # Even after a real reading was recorded, consecutive undetected reads on RPi MUST stay None (N/A)
        with patch.object(simulator, "isRpiPresent", True), \
             patch.object(simulator, "read_temp_sensor", side_effect=[26.4, None, None, None]), \
             patch.object(simulator, "read_secondary_temp_sensor", return_value=None), \
             patch.object(simulator, "read_heating_tank_temp_sensor", return_value=None), \
             patch("app.services.ph_sensor.PHSensorService", side_effect=RuntimeError("No ADS1115")), \
             patch("app.services.do_sensor.DOSensorService", side_effect=RuntimeError("No ADS1115")), \
             patch("app.services.salinity_sensor.SalinitySensorService", side_effect=RuntimeError("No ADS1115")):
            r0 = simulator.generate_sensor_reading()
            self.assertEqual(r0["temperature"], 26.4)
            self.assertTrue(r0["sensor_status"]["temperature"])

            for _ in range(3):
                r_na = simulator.generate_sensor_reading()
                self.assertIsNone(r_na["temperature"])
                self.assertFalse(r_na["sensor_status"]["temperature"])
                self.assertIsNone(r_na["heating_tank_temperature"])
                self.assertFalse(r_na["sensor_status"]["heating_tank_temperature"])

    # -------------------------------------------------------------------------
    # 3. INITIAL LAUNCH IN MAINTENANCE MODE: AERATOR VALVES CLOSED BY DEFAULT
    # -------------------------------------------------------------------------
    def test_initial_launch_maintenance_mode_closes_aerator_valves_by_default(self):
        # Even if aerator valves were previously open, initial startup maintenance mode closes them
        piUtils.setDoSolenoidValveCount(2)
        self.assertEqual(piUtils._dosvcounter, 2)

        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, "isRpiPresent", True), patch.object(piUtils, "GPIO", mock_gpio):
            state = piUtils.initialize_system_for_startup(self.app)

            self.assertTrue(state["active"])
            self.assertTrue(state["startup_maintenance"])
            self.assertFalse(state["components"]["aerator_valve_1"])
            self.assertFalse(state["components"]["aerator_valve_2"])
            self.assertEqual(piUtils._dosvcounter, 0)
            self.assertFalse(piUtils.doSolenoidValveOpen)
            self.assertFalse(piUtils.aeratorFanActive)

            # Both aerator solenoid GPIO pins must be set HIGH (CLOSED)
            mock_gpio.output.assert_any_call(piUtils.doSolenoidValve1, mock_gpio.HIGH)
            mock_gpio.output.assert_any_call(piUtils.doSolenoidValve2, mock_gpio.HIGH)

            # API endpoint reflects closed aerator valves
            res = self.client.get("/api/maintenance")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertFalse(data["components"]["aerator_valve_1"])
            self.assertFalse(data["components"]["aerator_valve_2"])

            # Manually open both in maintenance mode, then Return to Normal Mode -> reverts to CLOSED
            piUtils.set_maintenance_component("aerator_valves_both", True)
            self.assertTrue(piUtils.get_maintenance_state()["components"]["aerator_valve_1"])
            self.assertTrue(piUtils.get_maintenance_state()["components"]["aerator_valve_2"])

            mock_gpio.output.reset_mock()
            orig_startup = piUtils.STARTUP_PUMP_DURATION
            piUtils.STARTUP_PUMP_DURATION = 5.0
            try:
                piUtils.exit_maintenance_mode()
                self.assertEqual(piUtils._dosvcounter, 0)
                self.assertFalse(piUtils.doSolenoidValveOpen)
                mock_gpio.output.assert_any_call(piUtils.doSolenoidValve1, mock_gpio.HIGH)
                mock_gpio.output.assert_any_call(piUtils.doSolenoidValve2, mock_gpio.HIGH)
            finally:
                piUtils.cancel_pump_timers()
                piUtils.STARTUP_PUMP_DURATION = orig_startup

    def test_maintenance_js_default_aerator_valves_are_closed(self):
        js_code = (ROOT / "app" / "static" / "js" / "maintenance.js").read_text()
        self.assertIn("aerator_valve_1: false", js_code)
        self.assertIn("aerator_valve_2: false", js_code)


if __name__ == "__main__":
    unittest.main()
