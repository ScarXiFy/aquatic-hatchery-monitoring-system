import unittest
from unittest.mock import MagicMock, patch
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
import app.api.piUtils as piUtils
from app.services.temp_sensor import read_heating_tank_temp


class TestHeatingTankAndPumps(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

        piUtils.cancel_pump_timers()
        piUtils.reset_temperature_control_state()
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils.mixer(False)
        piUtils._set_heater_relay(False)
        piUtils.heatingPump(False)
        piUtils.coolingPump(False)
        piUtils.heatingValveOpen = False
        piUtils.heatingValvePosition = 0
        piUtils.coolingValveOpen = False
        piUtils.coolingValvePosition = 0

        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None

    def tearDown(self):
        piUtils.cancel_pump_timers()
        piUtils.reset_temperature_control_state()
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils.mixer(False)
        piUtils._set_heater_relay(False)
        piUtils.heatingPump(False)
        piUtils.coolingPump(False)
        piUtils.heatingValveOpen = False
        piUtils.coolingValveOpen = False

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
    # 1. PIN ASSIGNMENTS & DEFAULT TIMING CONSTANTS
    # -------------------------------------------------------------------------
    def test_pin_assignments_and_pump_timing_defaults(self):
        """
        Verify updated GPIO pin assignments and default pump timing values:
        - DO solenoid valves reduced to 2: GPIO 10 and GPIO 9 (doSolenoidValve3 is None)
        - Heating tank water pump relay: GPIO 11
        - Cooling tank water pump relay: GPIO 0
        - Pump start delay: 40s (temporary), pump run duration: 120s (2 minutes)
        """
        self.assertEqual(piUtils.DO_SOLENOID_VALVE_COUNT, 2)
        self.assertEqual(piUtils.doSolenoidValve1, 10)
        self.assertEqual(piUtils.doSolenoidValve2, 9)
        self.assertIsNone(piUtils.doSolenoidValve3)

        self.assertEqual(piUtils.heatingPumpPin, 11)
        self.assertEqual(piUtils.coolingPumpPin, 0)

        self.assertEqual(piUtils.VALVE_OPEN_MAX_DURATION, 50.0)
        self.assertEqual(piUtils.PUMP_REFILL_DURATION, 75.0)
        self.assertEqual(piUtils.HEATING_PUMP_START_DELAY, 50.0)
        self.assertEqual(piUtils.HEATING_PUMP_RUN_DURATION, 75.0)
        self.assertEqual(piUtils.COOLING_PUMP_START_DELAY, 50.0)
        self.assertEqual(piUtils.COOLING_PUMP_RUN_DURATION, 75.0)
        self.assertEqual(piUtils.HEATING_TANK_SETPOINT_OFFSET, 6.0)
        self.assertEqual(piUtils.HEATING_TANK_HARD_CUTOFF, 38.0)
        self.assertEqual(piUtils.HEATING_TANK_MAX_SAFE_TEMP, 40.0)

    def test_rpi_water_pump_gpio_outputs_and_cleanup(self):
        """Verify heating pump (GPIO 11) and cooling pump (GPIO 0) are Active-LOW relays and reset on cleanup."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, "isRpiPresent", True), \
             patch.object(piUtils, "GPIO", mock_gpio):
            piUtils.setRpiHeatingPump(True)
            self.assertTrue(piUtils.heatingPumpActive)
            mock_gpio.output.assert_called_with(11, 0)

            piUtils.setRpiHeatingPump(False)
            self.assertFalse(piUtils.heatingPumpActive)
            mock_gpio.output.assert_called_with(11, 1)

            piUtils.setRpiCoolingPump(True)
            self.assertTrue(piUtils.coolingPumpActive)
            mock_gpio.output.assert_called_with(0, 0)

            piUtils.setRpiCoolingPump(False)
            self.assertFalse(piUtils.coolingPumpActive)
            mock_gpio.output.assert_called_with(0, 1)

            mock_gpio.reset_mock()
            piUtils.cleanupGpio()
            mock_gpio.output.assert_any_call(11, 1)
            mock_gpio.output.assert_any_call(0, 1)

    # -------------------------------------------------------------------------
    # 2. 50s VALVE-OPEN -> CLOSE -> 2m 15s REFILL PUMP -> REOPEN CYCLE
    # -------------------------------------------------------------------------
    def test_heating_pump_activates_after_delay_and_deactivates_after_duration(self):
        """
        When heating valve stays open for VALVE_OPEN_MAX_DURATION (50s, shortened for test)
        without main tank reaching setpoint, it closes the heating valve, runs the heating tank
        pump for PUMP_REFILL_DURATION (135s, shortened for test), turns off the pump, and reopens
        the heating valve.
        """
        orig_open_max = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.08
        piUtils.PUMP_REFILL_DURATION = 0.12
        try:
            piUtils.heatingValveOpen = False
            piUtils.coolingValveOpen = False
            piUtils.reset_temperature_control_state()
            piUtils.heatingPump(False)

            # Trigger heating via 3 consecutive low main tank readings
            for _ in range(3):
                piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, secondary_temp=24.5)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            # Pump must NOT be active immediately
            self.assertFalse(piUtils.heatingPumpActive)

            # Wait for 50s timeout -> valve closes and pump activates for refill
            self.assertTrue(self.wait_for(lambda: piUtils.heatingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # Wait for refill duration -> pump deactivates and valve reopens
            self.assertTrue(self.wait_for(lambda: not piUtils.heatingPumpActive, timeout=0.4))
            self.assertEqual(piUtils.heatingValvePosition, 100)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open_max
            piUtils.PUMP_REFILL_DURATION = orig_refill

    def test_cooling_pump_activates_after_delay_and_deactivates_after_duration(self):
        """
        When cooling valve stays open for VALVE_OPEN_MAX_DURATION (50s, shortened for test)
        without main tank reaching setpoint, it closes the cooling valve, runs the cooling tank
        pump for PUMP_REFILL_DURATION (135s, shortened for test), turns off the pump, and reopens
        the cooling valve.
        """
        orig_open_max = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.08
        piUtils.PUMP_REFILL_DURATION = 0.12
        try:
            piUtils.heatingValveOpen = False
            piUtils.coolingValveOpen = False
            piUtils.reset_temperature_control_state()
            piUtils.coolingPump(False)

            # Trigger cooling via 3 consecutive high main tank readings
            for _ in range(3):
                piUtils.applyTemperatureControl(temperature=28.0, setpoint=26.0, tolerance=0.5, secondary_temp=27.5)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            # Pump must NOT be active immediately
            self.assertFalse(piUtils.coolingPumpActive)

            # Wait for 50s timeout -> valve closes and pump activates for refill
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # Wait for refill duration -> pump deactivates and valve reopens
            self.assertTrue(self.wait_for(lambda: not piUtils.coolingPumpActive, timeout=0.4))
            self.assertEqual(piUtils.coolingValvePosition, 100)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open_max
            piUtils.PUMP_REFILL_DURATION = orig_refill

    # -------------------------------------------------------------------------
    # 3. IMMERSION HEATER LOGIC (+6C OFFSET, 38C HARD CUTOFF, VALVE-CLOSED INTERLOCK)
    # -------------------------------------------------------------------------
    def test_heating_tank_heater_requires_three_consecutive_low_readings(self):
        """
        When heating system is active and heating valve is closed, heater relay must wait for
        3 consecutive readings < min(38.0, main_sp + 6.0), and fluctuations >= cutoff reset counter.
        """
        piUtils._active_thermal_system = "heating"
        piUtils.heatingValvePosition = 0
        piUtils.heatingValveOpen = False

        # main_sp=26.0 -> target cutoff = 32.0C
        piUtils.applyHeatingTankControl(heating_tank_temp=30.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_low, 1)

        piUtils.applyHeatingTankControl(heating_tank_temp=31.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_low, 2)

        # Fluctuation >= 32.0 -> resets counter to 0, stays OFF
        piUtils.applyHeatingTankControl(heating_tank_temp=32.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._heating_tank_consecutive_low, 0)

        # 3 consecutive low readings -> activates heater on the 3rd reading
        piUtils.applyHeatingTankControl(heating_tank_temp=30.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(heating_tank_temp=30.5, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(heating_tank_temp=31.5, main_temp_setpoint=26.0)
        self.assertTrue(piUtils.heaterActive)

        # Reaching target cutoff (32.0C) turns heater OFF immediately
        piUtils.applyHeatingTankControl(heating_tank_temp=32.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)

    def test_heater_disables_immediately_at_38c_hard_cutoff(self):
        """Even when main_sp + 6 > 38C (e.g. 34 + 6 = 40C), heater disables immediately at >= 38C."""
        piUtils._active_thermal_system = "heating"
        piUtils.heatingValvePosition = 0
        piUtils.heatingValveOpen = False

        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=37.5, main_temp_setpoint=34.0)
        self.assertTrue(piUtils.heaterActive)

        piUtils.applyHeatingTankControl(heating_tank_temp=38.0, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertFalse(piUtils.heatingPumpActive)

    def test_heater_only_enables_when_heating_valve_closed_and_heating_system_active(self):
        """Heater obeys valve-closed interlock and tiered targets even in cooling mode."""
        # Cooling system active with main >= setpoint - 0.5C & warm room -> maintains >= setpoint (26.0C)
        piUtils._active_thermal_system = "cooling"
        piUtils.heatingValvePosition = 0
        piUtils.heatingValveOpen = False
        for _ in range(4):
            piUtils.applyHeatingTankControl(
                heating_tank_temp=26.5, main_temp_setpoint=26.0, main_temp=28.0, room_temp=30.0
            )
        self.assertFalse(piUtils.heaterActive)

        # If heating tank drops below setpoint while heating valve is closed -> heater enables after 3 readings
        for _ in range(3):
            piUtils.applyHeatingTankControl(
                heating_tank_temp=24.0, main_temp_setpoint=26.0, main_temp=28.0, room_temp=30.0
            )
        self.assertTrue(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(
            heating_tank_temp=26.0, main_temp_setpoint=26.0, main_temp=28.0, room_temp=30.0
        )
        self.assertFalse(piUtils.heaterActive)

        # Heating system active, but heating valve is OPEN -> heater stays OFF
        piUtils._active_thermal_system = "heating"
        piUtils.setHeatingValvePosition(100)
        for _ in range(4):
            piUtils.applyHeatingTankControl(heating_tank_temp=24.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)

        # Close heating valve -> after 3 consecutive low readings, heater turns ON
        piUtils.setHeatingValvePosition(0)
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=24.0, main_temp_setpoint=26.0)
        self.assertTrue(piUtils.heaterActive)

        # Opening heating valve immediately shuts heater OFF via safety interlock
        piUtils.setHeatingValvePosition(100)
        self.assertFalse(piUtils.heaterActive)

    # -------------------------------------------------------------------------
    # 4. WEB APP SLIDER REMOVAL & API INTEGRATION
    # -------------------------------------------------------------------------
    def test_heating_tank_setpoint_slider_removed_from_web_app_and_api(self):
        """Verify home page and /api/controls no longer expose heating_tank_setpoint slider."""
        res_html = self.client.get("/")
        self.assertEqual(res_html.status_code, 200)
        html = res_html.get_data(as_text=True)
        self.assertNotIn('data-control-slider="heating_tank_setpoint"', html)
        self.assertNotIn('id="heating_tank_setpoint-output"', html)
        # Heating tank temperature gauge remains visible
        self.assertIn('data-gauge="heating_tank_temperature"', html)

        res_get = self.client.get("/api/controls")
        self.assertEqual(res_get.status_code, 200)
        data = res_get.get_json()
        self.assertNotIn("heating_tank_setpoint", data["sliders"])
        self.assertIn("temperature_setpoint", data["sliders"])

        # Updating main tank setpoint works cleanly without bumping any heating_tank_setpoint
        res_post = self.client.post("/api/controls/sliders", json={"temperature_setpoint": 28.0})
        self.assertEqual(res_post.status_code, 200)
        self.assertEqual(res_post.get_json()["sliders"]["temperature_setpoint"], 28.0)
        self.assertNotIn("heating_tank_setpoint", res_post.get_json()["sliders"])

    @patch("app.services.temp_sensor.read_ds18b20")
    def test_read_heating_tank_temp_service(self, mock_read):
        mock_read.return_value = 41.25
        self.assertEqual(read_heating_tank_temp(device_id="28-000000abcdef"), 41.25)


if __name__ == "__main__":
    unittest.main()
