import unittest
from unittest.mock import patch, mock_open
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
import app.api.piUtils as piUtils
from app.sensors.simulator import generate_sensor_reading
import app.sensors.simulator as simulator


class TestTempDebounceAndDoControl(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app_context = self.app.app_context()
        self.app_context.push()

        # Reset piUtils hardware/dummy states
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils.mainValve(False)
        piUtils.mixer(False)
        piUtils.setDoSolenoidValveCount(0)
        piUtils.doBleedValve(0.0)
        piUtils._last_do_trig_time = 0.0
        piUtils.reset_temperature_control_state()

        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None
        piUtils.cancel_pump_timers()

        simulator.current_temp = 26.0
        simulator.current_do = 7.2

    def tearDown(self):
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils.mainValve(False)
        piUtils.mixer(False)
        piUtils.setDoSolenoidValveCount(0)
        piUtils.reset_temperature_control_state()

        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None
        piUtils.cancel_pump_timers()

        self.app_context.pop()

    # -------------------------------------------------------------------------
    # 1. DO CONTROL LOGIC TESTS
    # -------------------------------------------------------------------------
    def test_do_control_closes_all_valves_and_fully_opens_bleed_between_setpoint_and_upper_deviation(self):
        """
        When DO is between setpoint (7.2) and setpoint + 0.3 (7.5),
        all DO aerator valves must be closed (count = 0, fan OFF) instead of
        maintaining current open valves, and the bleed valve must fully open (100%).
        """
        # Start with 2 open aerator valves, bleed valve at 50%, and fan ON
        piUtils.setDoSolenoidValveCount(2)
        piUtils.doBleedValve(50.0)
        self.assertEqual(piUtils._dosvcounter, 2)
        self.assertTrue(piUtils.aeratorFanActive)

        # Apply DO control at setpoint (7.2 mg/L)
        piUtils.applyDissolvedOxygenControl(do_level=7.2, setpoint=7.2, tolerance=0.3)
        self.assertEqual(piUtils._dosvcounter, 0)
        self.assertFalse(piUtils.doSolenoidValveOpen)
        self.assertFalse(piUtils.aeratorFanActive)
        self.assertEqual(piUtils.doBleedValvePercent, 100.0)

        # Re-open valves to test upper boundary within 0.3 deviation (7.45 mg/L)
        piUtils.setDoSolenoidValveCount(2)
        piUtils.doBleedValve(0.0)
        self.assertEqual(piUtils._dosvcounter, 2)
        piUtils.applyDissolvedOxygenControl(do_level=7.45, setpoint=7.2, tolerance=0.3)
        self.assertEqual(piUtils._dosvcounter, 0)
        self.assertFalse(piUtils.doSolenoidValveOpen)
        self.assertFalse(piUtils.aeratorFanActive)
        self.assertEqual(piUtils.doBleedValvePercent, 100.0)

        # Exactly at high threshold (7.5 mg/L)
        piUtils.setDoSolenoidValveCount(1)
        piUtils.doBleedValve(50.0)
        piUtils.applyDissolvedOxygenControl(do_level=7.5, setpoint=7.2, tolerance=0.3)
        self.assertEqual(piUtils._dosvcounter, 0)
        self.assertFalse(piUtils.aeratorFanActive)
        self.assertEqual(piUtils.doBleedValvePercent, 100.0)

    def test_do_control_recovers_between_low_and_setpoint(self):
        """
        When DO is recovering (between 6.9 and 7.2 mg/L),
        it should maintain the current number of open valves without closing them.
        """
        piUtils.setDoSolenoidValveCount(2)
        piUtils.applyDissolvedOxygenControl(do_level=7.05, setpoint=7.2, tolerance=0.3)
        self.assertEqual(piUtils._dosvcounter, 2)
        self.assertTrue(piUtils.aeratorFanActive)

    def test_do_control_enabled_when_reaching_0_3_below_setpoint(self):
        """
        When DO drops to or below setpoint - 0.3 (<= 6.9 mg/L),
        DO control is enabled: opens aerator solenoid valve (increments count),
        and closes bleed valve by 50% per step (100% -> 50% -> 0%).
        """
        piUtils.setDoSolenoidValveCount(0)
        piUtils.doBleedValve(100.0)
        piUtils._last_do_trig_time = 0.0

        # DO = 6.9 (exactly 0.3 below setpoint) -> 1st valve opens, bleed 100% -> 50%
        piUtils.applyDissolvedOxygenControl(do_level=6.9, setpoint=7.2, tolerance=0.3)
        self.assertEqual(piUtils._dosvcounter, 1)
        self.assertTrue(piUtils.doSolenoidValveOpen)
        self.assertTrue(piUtils.aeratorFanActive)
        self.assertAlmostEqual(piUtils.doBleedValvePercent, 50.0, places=1)

        # Next DO LOW trigger -> 2nd valve opens, bleed 50% -> 0%
        piUtils._last_do_trig_time = 0.0
        piUtils.applyDissolvedOxygenControl(do_level=6.9, setpoint=7.2, tolerance=0.3)
        self.assertEqual(piUtils._dosvcounter, 2)
        self.assertAlmostEqual(piUtils.doBleedValvePercent, 0.0, places=1)

    def test_do_control_high_do_above_upper_deviation(self):
        """
        When DO > setpoint + 0.3 (> 7.5 mg/L), all aerator valves are closed,
        and bleed valve is fully opened (100.0%).
        """
        piUtils.setDoSolenoidValveCount(2)
        piUtils.doBleedValve(0.0)
        piUtils._last_do_trig_time = 0.0

        piUtils.applyDissolvedOxygenControl(do_level=7.6, setpoint=7.2, tolerance=0.3)
        self.assertEqual(piUtils._dosvcounter, 0)
        self.assertFalse(piUtils.aeratorFanActive)
        self.assertEqual(piUtils.doBleedValvePercent, 100.0)

    # -------------------------------------------------------------------------
    # 2. 85°C SENSOR STARTUP FILTERING TESTS
    # -------------------------------------------------------------------------
    def test_parse_ds18b20_rejects_85c_power_on_reset(self):
        """
        _parse_ds18b20 should detect 85.0°C as power-on reset, retry,
        and if persistent reject it by returning None.
        """
        sample_85 = "72 01 4b 46 7f ff 0e 10 57 : crc=57 YES\n72 01 4b 46 7f ff 0e 10 57 t=85000\n"
        with patch("builtins.open", mock_open(read_data=sample_85)):
            with patch("time.sleep"):  # Avoid waiting during unit test
                result = piUtils._parse_ds18b20("/fake/device/w1_slave", "primary")
                self.assertIsNone(result)

    def test_parse_ds18b20_recovers_after_initial_85c(self):
        """
        _parse_ds18b20 waits for conversion: if first attempt is 85.0°C
        but second attempt is a valid temperature (e.g. 26.4°C), returns valid temp.
        """
        data_85 = "72 01 4b 46 7f ff 0e 10 57 : crc=57 YES\n72 01 4b 46 7f ff 0e 10 57 t=85000\n"
        data_valid = "72 01 4b 46 7f ff 0e 10 57 : crc=57 YES\n72 01 4b 46 7f ff 0e 10 57 t=26437\n"

        # Mock open returning 85.0 on 1st attempt, then 26.43 on 2nd attempt
        m_open = mock_open()
        m_open.side_effect = [
            mock_open(read_data=data_85).return_value,
            mock_open(read_data=data_valid).return_value,
        ]

        with patch("builtins.open", m_open):
            with patch("time.sleep"):
                result = piUtils._parse_ds18b20("/fake/device/w1_slave", "primary")
                self.assertEqual(result, 26.44)

    def test_simulator_ignores_85c_sensor_reading(self):
        """
        simulator.generate_sensor_reading must reject 85.0°C as undetected (None -> N/A on gauge)
        and not overwrite current_temp or trigger cooling.
        """
        simulator.current_temp = 25.5
        with patch("app.sensors.simulator.read_temp_sensor", return_value=85.0):
            reading = generate_sensor_reading()
            self.assertIsNone(reading["temperature"])
            self.assertFalse(reading["sensor_status"]["temperature"])
            self.assertEqual(simulator.current_temp, 25.5)
            self.assertFalse(piUtils.coolingSystemActive)

    # -------------------------------------------------------------------------
    # 3. THREE CONSECUTIVE TEMPERATURE READINGS TESTS (>= and <= 0.5 DEVIATION)
    # -------------------------------------------------------------------------
    def test_cooling_triggers_only_after_three_consecutive_high_readings(self):
        """
        Cooling system must NOT trigger on 1 or 2 high readings;
        it must wait until three consecutive readings reach or exceed the threshold (>= setpoint + 0.5).
        """
        # Setpoint = 26.0, tolerance = 0.5 -> threshold = 26.5
        # Reading 1: 27.0 (>= 26.5) -> should NOT trigger cooling
        piUtils.applyTemperatureControl(temperature=27.0, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 1)

        # Reading 2: 27.2 (>= 26.5) -> should NOT trigger cooling yet
        piUtils.applyTemperatureControl(temperature=27.2, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 2)

        # Reading 3: 27.1 (>= 26.5) -> 3rd consecutive reading triggers cooling!
        piUtils.applyTemperatureControl(temperature=27.1, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils.last_temp_system, "cooling")

    def test_cooling_triggers_at_exact_half_degree_boundary_after_three_consecutive_readings(self):
        """
        Cooling must trigger when reading reaches EXACTLY setpoint + 0.5 (e.g. 32.5 with setpoint 32.0),
        not waiting until > 32.5, requiring 3 consecutive readings at or above 32.5.
        """
        # Setpoint = 32.0, tolerance = 0.5 -> threshold = 32.5
        # Reading 1: exactly 32.5 -> not triggered yet (1/3)
        piUtils.applyTemperatureControl(temperature=32.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 1)

        # Reading 2: exactly 32.5 -> not triggered yet (2/3)
        piUtils.applyTemperatureControl(temperature=32.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 2)

        # Fluctuation back into stable band (32.4C < 32.5C) -> counter resets to 0
        piUtils.applyTemperatureControl(temperature=32.4, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 0)

        # Reading 1 again: 32.5 -> not triggered (1/3)
        piUtils.applyTemperatureControl(temperature=32.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 1)

        # Reading 2 again: 32.5 -> not triggered (2/3)
        piUtils.applyTemperatureControl(temperature=32.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 2)

        # Reading 3: 32.5 -> 3rd consecutive reading triggers cooling!
        piUtils.applyTemperatureControl(temperature=32.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils.last_temp_system, "cooling")

    def test_fluctuation_resets_consecutive_high_readings_counter(self):
        """
        If temperature fluctuates back into the normal range before reaching 3 consecutive
        high readings, the counter must reset to 0 and cooling must NOT trigger.
        """
        # Reading 1: High
        piUtils.applyTemperatureControl(temperature=27.0, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 1)

        # Reading 2: Fluctuates back into stable range (26.2C)
        piUtils.applyTemperatureControl(temperature=26.2, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 0)

        # Reading 3: High again -> starts at count 1, does NOT trigger
        piUtils.applyTemperatureControl(temperature=27.0, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 1)

    def test_heating_triggers_only_after_three_consecutive_low_readings(self):
        """
        Heating system must NOT trigger on 1 or 2 low readings;
        it must wait until three consecutive readings drop below the threshold (<= setpoint - 0.5).
        """
        # Setpoint = 26.0, tolerance = 0.5 -> low threshold = 25.5
        # Start with heating valve closed
        piUtils.heatingValveOpen = False
        # Reading 1: 25.0 (<= 25.5) -> should NOT trigger heating or open heating valve
        piUtils.applyTemperatureControl(temperature=25.0, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertFalse(piUtils.heatingValveOpen)
        self.assertEqual(piUtils._temp_consecutive_low, 1)

        # Reading 2: 24.8 (<= 25.5) -> should NOT trigger heating or open heating valve yet
        piUtils.applyTemperatureControl(temperature=24.8, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertFalse(piUtils.heatingValveOpen)
        self.assertEqual(piUtils._temp_consecutive_low, 2)

        # Reading 3: 24.9 (<= 25.5) -> 3rd consecutive reading triggers heating!
        piUtils.applyTemperatureControl(temperature=24.9, setpoint=26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils.last_temp_system, "heating")

    def test_heating_triggers_at_exact_half_degree_boundary_after_three_consecutive_readings(self):
        """
        Heating must trigger when reading reaches EXACTLY setpoint - 0.5 (e.g. 31.5 with setpoint 32.0),
        not waiting until < 31.5, requiring 3 consecutive readings at or below 31.5.
        """
        # Setpoint = 32.0, tolerance = 0.5 -> low threshold = 31.5
        # Reading 1: exactly 31.5 -> not triggered yet (1/3)
        piUtils.applyTemperatureControl(temperature=31.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_low, 1)

        # Reading 2: exactly 31.5 -> not triggered yet (2/3)
        piUtils.applyTemperatureControl(temperature=31.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_low, 2)

        # Fluctuation back into stable band (31.6C > 31.5C) -> counter resets to 0
        piUtils.applyTemperatureControl(temperature=31.6, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_low, 0)

        # Reading 1 again: 31.5 -> not triggered (1/3)
        piUtils.applyTemperatureControl(temperature=31.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_low, 1)

        # Reading 2 again: 31.5 -> not triggered (2/3)
        piUtils.applyTemperatureControl(temperature=31.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_low, 2)

        # Reading 3: 31.5 -> 3rd consecutive reading triggers heating!
        piUtils.applyTemperatureControl(temperature=31.5, setpoint=32.0, tolerance=0.5, secondary_temp=32.0)
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils.last_temp_system, "heating")

    def test_cooling_mode_switches_to_heating_valve_at_minus_half_degree(self):
        """
        When cooling is active, cooling valve stays open until -0.5 from setpoint is reached,
        then switches continuously to the heating valve (with heater OFF).
        """
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=27.0, setpoint=26.0, tolerance=0.5, room_temp=28.0)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        # At 26.0C (above 25.5C) -> cooling valve remains open
        piUtils.applyTemperatureControl(temperature=26.0, setpoint=26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        # At 25.5C (setpoint - 0.5) -> switches to heating valve 100% continuously
        piUtils.applyTemperatureControl(temperature=25.5, setpoint=26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertFalse(piUtils.heaterActive)

    # -------------------------------------------------------------------------
    # 4. ROOM TEMP SENSOR DEBOUNCING TESTS (+-0.5C FOR 3 CONSECUTIVE READINGS)
    # -------------------------------------------------------------------------
    def test_room_temp_colder_3_readings_activates_heating_mode_and_switches_at_setpoint(self):
        """
        Room temp sensor detecting room colder than setpoint by >= 0.5C for 3 consecutive readings
        activates heating mode and opens heating valve when main tank is not yet met.
        """
        # Reading 1 & 2: room = 24.0C (<= 25.5C) -> debounced
        piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, room_temp=24.0)
        self.assertIsNone(piUtils._active_thermal_system)
        self.assertEqual(piUtils._room_consecutive_cold, 1)

        piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, room_temp=24.0)
        self.assertIsNone(piUtils._active_thermal_system)
        self.assertEqual(piUtils._room_consecutive_cold, 2)

        # Fluctuation back into neutral room band resets counter
        piUtils.applyTemperatureControl(temperature=25.8, setpoint=26.0, tolerance=0.5, room_temp=26.0)
        self.assertIsNone(piUtils._active_thermal_system)
        self.assertEqual(piUtils._room_consecutive_cold, 0)

        # 3 consecutive cold room readings -> Heating mode active, heating valve OPEN (100%)
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, room_temp=24.0)
        self.assertEqual(piUtils._active_thermal_system, "heating")
        self.assertTrue(piUtils.heatingSystemActive)
        self.assertTrue(piUtils.heatingValveOpen)
        self.assertFalse(piUtils.coolingValveOpen)
        self.assertTrue(piUtils.mixerActive)

    def test_room_temp_warmer_3_readings_switches_from_heating_to_cooling_mode(self):
        """
        When heating mode is active and room temp becomes warmer (>= setpoint + 0.5C)
        for 3 consecutive readings, switches to cooling mode and disables immersion heater.
        """
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=24.0, setpoint=26.0, tolerance=0.5, room_temp=23.0)
        self.assertEqual(piUtils._active_thermal_system, "heating")

        # 2 warm room readings -> still in heating mode
        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=27.0, setpoint=26.0, tolerance=0.5, room_temp=28.0)
            self.assertEqual(piUtils._active_thermal_system, "heating")

        # 3rd warm room reading -> switches to cooling mode, cooling valve OPEN (100%)
        piUtils.applyTemperatureControl(temperature=27.0, setpoint=26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils._active_thermal_system, "cooling")
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertTrue(piUtils.coolingValveOpen)
        self.assertFalse(piUtils.heatingValveOpen)
        self.assertFalse(piUtils.heaterActive)


if __name__ == "__main__":
    unittest.main()
