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
        Test sensor-based heater control (with 2.0C offset below setpoint to prevent thermal overshoot):
        1. When heating tank sensor temp < setpoint - 2.0C (< 38.0C) for 3 consecutive readings, heater activates.
        2. When heating tank sensor temp >= setpoint - 2.0C (>= 38.0C), heater deactivates immediately on 1st reading.
        """
        piUtils.applyHeatingTankControl(heating_tank_temp=35.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(heating_tank_temp=35.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(heating_tank_temp=35.0, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)

        # Still below 38.0C -> heater remains ON
        piUtils.applyHeatingTankControl(heating_tank_temp=37.9, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)

        # Deactivation at >= 38.0C (2.0C below setpoint 40.0C) happens immediately on the 1st reading
        piUtils.applyHeatingTankControl(heating_tank_temp=38.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)

        piUtils.applyHeatingTankControl(heating_tank_temp=42.5, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)

    def test_heater_stays_off_when_heating_tank_sensor_unavailable(self):
        """Test that if heating tank sensor returns None, heater relay is safely turned OFF."""
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=35.0, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)

        piUtils.applyHeatingTankControl(heating_tank_temp=None, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)

    def test_rpi_gpio_mixer_and_heater_outputs(self):
        """Test GPIO pin outputs on RPi mode for mixerPin and heatingSystemPin."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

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
        """Test applyTemperatureControl activates heating and keeps mixer always enabled even when stabilized."""
        piUtils.reset_temperature_control_state()
        # Temperature = 24.0, setpoint = 26.0, tolerance = 0.5 (low = 25.5, requires 3 consecutive readings)
        for _ in range(3):
            piUtils.applyTemperatureControl(24.0, 26.0, tolerance=0.5, secondary_temp=24.2)
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertFalse(piUtils.coolingValveOpen)
        self.assertTrue(piUtils.mixerActive)

        # Temperature returns to stable = 26.0 -> mixer stays ALWAYS enabled
        piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertFalse(piUtils.heatingValveOpen)
        self.assertTrue(piUtils.mixerActive)
        self.assertIsNone(piUtils._mixer_timer)

    def test_mixing_fan_remains_on_when_heating_disabled_by_mixing_tank_overtemp(self):
        """
        Even when the heating system is disabled because the mixing tank exceeded the limit
        or main tank stabilizes, the mixing fan (mixer motor) remains ALWAYS ON.
        """
        piUtils.reset_temperature_control_state()
        # 1. Trigger heating mode with 3 low readings on main tank
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, secondary_temp=25.0)
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)

        # 2. Exceed limit in mixing tank (3 consecutive readings at 28.2 C)
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, secondary_temp=28.2)

        # Heating system disabled, heating valve still open
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertTrue(piUtils._heating_disabled_by_mixing)

        # Mixing fan must REMAIN ON
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)
        self.assertIsNone(piUtils._mixer_timer)

        # 3. Main tank returns to stable temperature (26.0 C) -> mixer stays ALWAYS enabled
        piUtils.applyTemperatureControl(temperature=26.0, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertFalse(piUtils._heating_disabled_by_mixing)
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)
        self.assertIsNone(piUtils._mixer_timer)

    def test_mixing_fan_remains_on_when_cooling_disabled_by_mixing_tank_undertemp(self):
        """
        Even when the cooling system is disabled because the mixing tank dropped below setpoint
        or main tank stabilizes, the mixing fan (mixer motor) remains ALWAYS ON.
        """
        piUtils.reset_temperature_control_state()
        # 1. Trigger cooling mode with 3 high readings on main tank
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=28.0, setpoint=26.0, tolerance=0.5, secondary_temp=27.0)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)

        # 2. Exceed limit in mixing tank (3 consecutive readings at 23.5 C)
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=28.0, setpoint=26.0, tolerance=0.5, secondary_temp=23.5)

        # Cooling system disabled, cooling valve still open
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertTrue(piUtils._cooling_disabled_by_mixing)

        # Mixing fan must REMAIN ON
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)
        self.assertIsNone(piUtils._mixer_timer)

        # 3. Main tank returns to stable temperature (26.0 C) -> mixer stays ALWAYS enabled
        piUtils.applyTemperatureControl(temperature=26.0, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertFalse(piUtils._cooling_disabled_by_mixing)
        self.assertTrue(piUtils.mixerActive)
        self.assertTrue(piUtils.mixingFanActive)
        self.assertIsNone(piUtils._mixer_timer)


if __name__ == "__main__":
    unittest.main()
