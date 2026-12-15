import unittest
from unittest.mock import MagicMock, patch
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
import app.api.piUtils as piUtils


class TestMixerAndHeating(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app_context = self.app.app_context()
        self.app_context.push()

        # Reset states
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils.mixer(False)
        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None
        piUtils.cancel_pump_timers()

        piUtils.coolingSystemActive = False
        piUtils.heatingSystemActive = False
        piUtils.mixerActive = False
        piUtils.heaterActive = False
        piUtils.heatingPumpActive = False
        piUtils.coolingPumpActive = False
        piUtils.reset_temperature_control_state()

    def tearDown(self):
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils.mixer(False)
        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None
        piUtils.cancel_pump_timers()
        piUtils.heatingPump(False)
        piUtils.coolingPump(False)

        self.app_context.pop()

    def wait_for(self, condition, timeout=1.0, interval=0.01):
        start = time.time()
        while time.time() - start < timeout:
            if condition():
                return True
            time.sleep(interval)
        return condition()

    def test_mixer_enables_when_cooling_turns_on(self):
        """Test mixer enables immediately when cooling system turns ON."""
        self.assertFalse(piUtils.mixerActive)
        piUtils.coolingSystem(True)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertTrue(piUtils.mixerActive)

    def test_mixer_enables_when_heating_turns_on(self):
        """Test mixer enables immediately when heating system turns ON."""
        self.assertFalse(piUtils.mixerActive)
        piUtils.heatingSystem(True)
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.mixerActive)

    def test_mixer_remains_enabled_after_cooling_disabled(self):
        """Test mixer stays always enabled after cooling is disabled (no shutoff timer)."""
        piUtils.coolingSystem(True)
        self.assertTrue(piUtils.mixerActive)

        # Disable cooling
        piUtils.coolingSystem(False)
        self.assertFalse(piUtils.coolingSystemActive)
        # Mixer must remain ON with no shutdown timer
        self.assertTrue(piUtils.mixerActive)
        self.assertIsNone(piUtils._mixer_timer)

    def test_mixer_always_enabled_across_system_transitions(self):
        """Test mixer stays always enabled across cooling/heating transitions with no timer."""
        piUtils.coolingSystem(True)
        piUtils.coolingSystem(False)
        self.assertTrue(piUtils.mixerActive)
        self.assertIsNone(piUtils._mixer_timer)

        piUtils.heatingSystem(True)
        self.assertIsNone(piUtils._mixer_timer)
        self.assertTrue(piUtils.mixerActive)

        piUtils.heatingSystem(False)
        self.assertIsNone(piUtils._mixer_timer)
        self.assertTrue(piUtils.mixerActive)

    def test_mixer_remains_on_if_other_system_active(self):
        """Test mixer stays ON without shutoff timer if one system is disabled while the other is still active."""
        piUtils.coolingSystem(True)
        piUtils.heatingSystem(True)
        self.assertTrue(piUtils.mixerActive)

        # Disable cooling while heating remains active
        piUtils.coolingSystem(False)
        self.assertIsNone(piUtils._mixer_timer)
        self.assertTrue(piUtils.mixerActive)

    def test_heater_sensor_based_activation_and_deactivation(self):
        """
        Test sensor-based heater control (+6C above main tank setpoint, capped at 38C hard cutoff):
        1. When heating mode is active, heating valve is closed, and heating tank temp < min(38C, main_sp + 6C)
           for 3 consecutive readings, heater activates.
        2. When heating tank temp reaches >= min(38C, main_sp + 6C) (or >= 38C), heater deactivates immediately.
        """
        piUtils._active_thermal_system = "heating"
        piUtils.setHeatingValvePosition(0)
        # Main setpoint = 34.0C -> +6C = 40.0C, capped at 38.0C hard cutoff
        piUtils.applyHeatingTankControl(heating_tank_temp=35.0, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(heating_tank_temp=35.0, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(heating_tank_temp=35.0, main_temp_setpoint=34.0)
        self.assertTrue(piUtils.heaterActive)

        # Still below 38.0C -> heater remains ON
        piUtils.applyHeatingTankControl(heating_tank_temp=37.9, main_temp_setpoint=34.0)
        self.assertTrue(piUtils.heaterActive)

        # Deactivation at >= 38.0C happens immediately on the 1st reading
        piUtils.applyHeatingTankControl(heating_tank_temp=38.0, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)

        piUtils.applyHeatingTankControl(heating_tank_temp=40.5, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)

    def test_heater_stays_off_when_heating_tank_sensor_unavailable(self):
        """Test that if heating tank sensor returns None, heater relay is safely turned OFF."""
        piUtils._active_thermal_system = "heating"
        piUtils.setHeatingValvePosition(0)
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=35.0, main_temp_setpoint=34.0)
        self.assertTrue(piUtils.heaterActive)

        piUtils.applyHeatingTankControl(heating_tank_temp=None, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)

    def test_rpi_gpio_mixer_and_heater_outputs(self):
        """Test GPIO pin outputs on RPi mode for mixerPin and heatingSystemPin (with heating valve closed)."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0
        piUtils.setHeatingValvePosition(0)

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio):

            piUtils.setMixer(True)
            mock_gpio.output.assert_called_with(piUtils.mixerPin, 0)

            piUtils.setMixer(False)
            mock_gpio.output.assert_called_with(piUtils.mixerPin, 1)

            piUtils._setRpiHeaterRelay(True)
            mock_gpio.output.assert_called_with(piUtils.heatingSystemPin, 1)

            piUtils._setRpiHeaterRelay(False)
            mock_gpio.output.assert_called_with(piUtils.heatingSystemPin, 0)

    def test_cleanup_gpio(self):
        """Test cleanupGpio cancels mixer timer, stops heating, turns off mixer/heater, and cleans up GPIO."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        piUtils.mixerActive = True
        piUtils.heatingSystemActive = True
        piUtils.heaterActive = True

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio):

            piUtils.cleanupGpio()
            self.assertFalse(piUtils.mixerActive)
            self.assertFalse(piUtils.heatingSystemActive)
            self.assertFalse(piUtils.heaterActive)
            mock_gpio.output.assert_any_call(piUtils.mixerPin, 1)
            mock_gpio.output.assert_any_call(piUtils.heatingSystemPin, 0)
            mock_gpio.cleanup.assert_called_once()

    def test_apply_temperature_control_activates_heating_and_mixer(self):
        """Test applyTemperatureControl activates heating, switches to cooling valve at setpoint, and keeps mixer always ON."""
        piUtils.reset_temperature_control_state()
        # Room temp = 24.2, main = 24.0, setpoint = 26.0, tolerance = 0.5 -> 3 readings activate heating mode
        for _ in range(3):
            piUtils.applyTemperatureControl(24.0, 26.0, tolerance=0.5, room_temp=24.2)
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertFalse(piUtils.coolingValveOpen)
        self.assertTrue(piUtils.mixerActive)

        # Temperature reaches setpoint + tolerance (26.5C) -> heating valve closes, cooling valve opens continuously, mixer stays ON
        piUtils.applyTemperatureControl(26.5, 26.0, tolerance=0.5, room_temp=24.2)
        self.assertFalse(piUtils.heatingValveOpen)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertTrue(piUtils.mixerActive)
        self.assertIsNone(piUtils._mixer_timer)

    def test_mixer_remains_on_when_room_temp_switches_between_heating_and_cooling_modes(self):
        """
        Even as the room temp sensor switches the system between heating mode and cooling mode,
        the mixer motor remains ALWAYS ON.
        """
        piUtils.reset_temperature_control_state()
        # 1. Room colder (24.0C) -> Heating mode
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, room_temp=24.0)
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)

        # 2. Room warms (28.0C >= 26.5C) for 3 readings -> Cooling mode
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=27.0, setpoint=26.0, tolerance=0.5, room_temp=28.0)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertFalse(piUtils.heatingValveOpen)
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)
        self.assertIsNone(piUtils._mixer_timer)

        # 3. Main tank reaches -0.5 from setpoint (25.5C) -> switches to heating valve continuously, mixer stays ON
        piUtils.applyTemperatureControl(temperature=25.5, setpoint=26.0, tolerance=0.5, room_temp=28.0)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertFalse(piUtils.coolingValveOpen)
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)
        self.assertIsNone(piUtils._mixer_timer)


if __name__ == "__main__":
    unittest.main()
