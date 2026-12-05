import unittest
from unittest.mock import MagicMock, patch
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.models import save_motor_state, load_motor_state, init_motor_state
import app.api.piUtils as piUtils


class TestMotorInitAndPersistence(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app_context = self.app.app_context()
        self.app_context.push()
        save_motor_state("bleed_valve", 0)

    def tearDown(self):
        save_motor_state("bleed_valve", 0)
        self.app_context.pop()

    def test_database_motor_state_crud(self):
        """Test save_motor_state, load_motor_state, and init_motor_state."""
        init_motor_state()
        pos = load_motor_state("bleed_valve")
        self.assertIsNotNone(pos)
        self.assertEqual(pos, 0)

        # Update position to 2
        save_motor_state("bleed_valve", 2)
        pos2 = load_motor_state("bleed_valve")
        self.assertEqual(pos2, 2)

    def test_motor_init_when_saved_position_greater_than_zero(self):
        """Test initializeBleedValveMotor restores saved position without physical motor movement."""
        save_motor_state("bleed_valve", 1)
        piUtils.motorInit = False

        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio), \
             patch('time.sleep', return_value=None):

            piUtils.initializeBleedValveMotor()
            self.assertTrue(piUtils.motorInit)
            self.assertFalse(piUtils.bleedValveDriverEnabled)
            self.assertEqual(piUtils.doBleedValvePercent, 50.0)
            self.assertEqual(load_motor_state("bleed_valve"), 1)

            # Verify ENABLE pin is pulled HIGH to keep driver disabled when idle
            mock_gpio.output.assert_called_once_with(piUtils.bleedValveEnablePin, 1)
            # Verify NO step pulses were sent (no motor movement during startup)
            step_high_calls = [c for c in mock_gpio.output.call_args_list if c == unittest.mock.call(piUtils.bleedValveStepPin, 1)]
            self.assertEqual(len(step_high_calls), 0)

    def test_set_do_bleed_valve_blocked_when_not_initialized(self):
        """Test setDoBleedValveMotor skips movement if motorInit is False."""
        piUtils.motorInit = False
        piUtils.doBleedValvePercent = 0.0

        with patch('logging.critical') as mock_critical:
            piUtils.setDoBleedValveMotor(50.0)
            self.assertEqual(piUtils.doBleedValvePercent, 0.0)
            mock_critical.assert_called_with("[RPI] Bleed valve motor not initialized! Movement skipped.")

    def test_set_do_bleed_valve_persists_state_after_movement(self):
        """Test setDoBleedValveMotor enables driver during movement, disables afterward, updates percent, and persists state to DB."""
        piUtils.motorInit = True
        piUtils.doBleedValvePercent = 0.0

        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio), \
             patch.object(piUtils, 'CW', 1), \
             patch.object(piUtils, 'CCW', 0), \
             patch('time.sleep', return_value=None):

            piUtils.setDoBleedValveMotor(100.0)
            self.assertEqual(piUtils.doBleedValvePercent, 100.0)
            self.assertEqual(load_motor_state("bleed_valve"), 2)
            self.assertFalse(piUtils.bleedValveDriverEnabled)
            step_high_calls = [
                c for c in mock_gpio.output.call_args_list
                if c == unittest.mock.call(piUtils.bleedValveStepPin, 1)
            ]
            self.assertEqual(len(step_high_calls), 600)
            enable_calls = [
                c for c in mock_gpio.output.call_args_list
                if c.args[0] == piUtils.bleedValveEnablePin
            ]
            self.assertEqual(
                enable_calls,
                [
                    unittest.mock.call(piUtils.bleedValveEnablePin, 0),
                    unittest.mock.call(piUtils.bleedValveEnablePin, 1),
                ],
            )
            self.assertEqual(
                mock_gpio.output.call_args_list[-1],
                unittest.mock.call(piUtils.bleedValveEnablePin, 1),
            )

    def test_bleed_valve_disables_driver_after_maintenance_step_and_on_error(self):
        """Test _step_bleed_valve_motor always disables the driver after stepping or on GPIO error."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio), \
             patch('time.sleep', return_value=None):

            piUtils._step_bleed_valve_motor(0, 5)
            self.assertFalse(piUtils.bleedValveDriverEnabled)
            self.assertEqual(
                mock_gpio.output.call_args_list[0],
                unittest.mock.call(piUtils.bleedValveEnablePin, 0),
            )
            self.assertEqual(
                mock_gpio.output.call_args_list[-1],
                unittest.mock.call(piUtils.bleedValveEnablePin, 1),
            )

        # Simulate a GPIO error mid-step and verify driver is still disabled in finally
        call_count = {"n": 0}
        def failing_output(pin, val):
            call_count["n"] += 1
            if pin == piUtils.bleedValveStepPin and call_count["n"] == 3:
                raise RuntimeError("simulated step fault")

        mock_gpio_err = MagicMock()
        mock_gpio_err.HIGH = 1
        mock_gpio_err.LOW = 0
        mock_gpio_err.output.side_effect = failing_output

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio_err), \
             patch('time.sleep', return_value=None):

            piUtils._step_bleed_valve_motor(0, 5)
            self.assertFalse(piUtils.bleedValveDriverEnabled)
            self.assertEqual(
                mock_gpio_err.output.call_args_list[-1],
                unittest.mock.call(piUtils.bleedValveEnablePin, 1),
            )

    def test_enable_and_disable_bleed_valve_motor(self):
        """Test enableBleedValveMotor and disableBleedValveMotor pin outputs and flags."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio):

            piUtils.enableBleedValveMotor()
            self.assertTrue(piUtils.bleedValveDriverEnabled)
            mock_gpio.output.assert_called_with(piUtils.bleedValveEnablePin, 0)

            piUtils.disableBleedValveMotor()
            self.assertFalse(piUtils.bleedValveDriverEnabled)
            mock_gpio.output.assert_called_with(piUtils.bleedValveEnablePin, 1)

    def test_cleanup_gpio(self):
        """Test cleanupGpio sets ENABLE pin HIGH and calls GPIO.cleanup()."""
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, 'isRpiPresent', True), \
             patch.object(piUtils, 'GPIO', mock_gpio):

            piUtils.cleanupGpio()
            self.assertFalse(piUtils.bleedValveDriverEnabled)
            mock_gpio.output.assert_called_with(piUtils.bleedValveEnablePin, 1)
            mock_gpio.cleanup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
