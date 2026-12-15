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
import app.api.routes as routes
from app.models import create_sensor_reading, update_control_settings
import app.services.temp_sensor as temp_sensor


class TestRoomTempControlAndHeaterLogic(unittest.TestCase):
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
        piUtils.heatingValveOpen = False
        piUtils.heatingValvePosition = 0
        piUtils._last_synced_heating_valve_open = False
        piUtils.coolingValveOpen = False
        piUtils.coolingValvePosition = 0
        piUtils._last_synced_cooling_valve_open = False
        piUtils.reset_temperature_control_state()

    def tearDown(self):
        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()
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
    # 1. HEATING TANK SETPOINT REMOVED FROM WEB APP & API
    # -------------------------------------------------------------------------
    def test_heating_tank_setpoint_removed_from_templates_and_api(self):
        home_html = (ROOT / "app" / "templates" / "home.html").read_text()
        index_html = (ROOT / "app" / "templates" / "index.html").read_text()

        # Slider removed from web app templates
        self.assertNotIn('data-control-slider="heating_tank_setpoint"', home_html)
        self.assertNotIn('id="heating_tank_setpoint-output"', home_html)
        self.assertNotIn('data-control-slider="heating_tank_setpoint"', index_html)

        # Heating Temperature gauge kept without setpoint arm/label overlay
        self.assertIn('data-metric-card="heating_tank_temperature"', home_html)
        self.assertIn('data-gauge="heating_tank_temperature"', home_html)
        self.assertNotIn('data-gauge-setpoint="heating_tank_temperature"', home_html)
        self.assertNotIn('id="heating_tank_temperature-setpoint-value"', home_html)

        # GET /api/controls does not return heating_tank_setpoint
        res = self.client.get("/api/controls")
        self.assertEqual(res.status_code, 200)
        sliders = res.get_json()["sliders"]
        self.assertNotIn("heating_tank_setpoint", sliders)
        self.assertIn("temperature_setpoint", sliders)
        self.assertIn("dissolved_oxygen_setpoint", sliders)
        self.assertIn("led_intensity", sliders)

        # POST /api/controls/sliders ignores heating_tank_setpoint cleanly
        post_res = self.client.post(
            "/api/controls/sliders",
            json={"temperature_setpoint": 28.0, "heating_tank_setpoint": 39.0},
        )
        self.assertEqual(post_res.status_code, 200)
        post_sliders = post_res.get_json()["sliders"]
        self.assertEqual(post_sliders["temperature_setpoint"], 28.0)
        self.assertNotIn("heating_tank_setpoint", post_sliders)

    # -------------------------------------------------------------------------
    # 2. MIXING TANK SENSOR RENAMED TO ROOM TEMP SENSOR
    # -------------------------------------------------------------------------
    def test_mixing_sensor_renamed_to_room_temp_sensor_across_ui_and_backend(self):
        base_html = (ROOT / "app" / "templates" / "base.html").read_text()
        cal_js = (ROOT / "app" / "static" / "js" / "calibration.js").read_text()

        self.assertIn("Room Temp", base_html)
        self.assertIn("Room Temperature Sensor", base_html)
        self.assertNotIn("Mixing Temp", base_html)
        self.assertNotIn("Mixing Tank Temperature Sensor", base_html)

        self.assertIn('name: "Room Temperature Sensor"', cal_js)
        self.assertIn('channelLabel: "DS18B20 1-Wire (Room Temp)"', cal_js)

        # Backend sensor service & piUtils aliases
        self.assertEqual(temp_sensor.ROOM_TEMP_DEVICE_ID, temp_sensor.MIXING_TANK_DEVICE_ID)
        self.assertTrue(callable(temp_sensor.read_room_temp))
        self.assertTrue(callable(piUtils.read_room_temp_sensor))

        # Models accept room_temperature and expose it on readings
        reading = create_sensor_reading({
            "temperature": 26.0,
            "room_temperature": 23.5,
            "heating_tank_temperature": 31.0,
            "dissolved_oxygen": 1.16,
            "salinity": 0.85,
            "ph": 1.60,
        })
        self.assertEqual(reading["room_temperature"], 23.5)
        self.assertEqual(reading["raw_room_temperature"], 23.5)

        # Calibration API accepts room_temp alias
        cal_res = self.client.get("/api/calibrations/room_temp")
        self.assertEqual(cal_res.status_code, 200)

    # -------------------------------------------------------------------------
    # 3. 90% CLOSED STATE REMOVED (VALVES & MAINTENANCE MODE)
    # -------------------------------------------------------------------------
    def test_90_percent_closed_state_removed_everywhere(self):
        self.assertEqual(piUtils.WATER_VALVE_POSITIONS, (0, 100))

        with self.assertRaises(ValueError):
            piUtils.setHeatingValvePosition(90)
        with self.assertRaises(ValueError):
            piUtils.setCoolingValvePosition(90)

        # Maintenance mode HTML has no SF (90%) button
        base_html = (ROOT / "app" / "templates" / "base.html").read_text()
        self.assertNotIn('data-maint-valve-value="90"', base_html)
        self.assertIn('data-maint-valve-value="0"', base_html)
        self.assertIn('data-maint-valve-value="100"', base_html)

        # Maintenance API rejects 90 for heating_valve and cooling_valve
        self.client.post("/api/maintenance/mode", json={"active": True})
        r1 = self.client.post("/api/maintenance/component", json={"component": "heating_valve", "state": 90})
        r2 = self.client.post("/api/maintenance/component", json={"component": "cooling_valve", "state": 90})
        self.assertEqual(r1.status_code, 400)
        self.assertEqual(r2.status_code, 400)

        r3 = self.client.post("/api/maintenance/component", json={"component": "heating_valve", "state": 100})
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.get_json()["components"]["heating_valve"], 100)
        self.client.post("/api/maintenance/mode", json={"active": False})

    # -------------------------------------------------------------------------
    # 4. ROOM TEMP DRIVES HEATING SYSTEM MODE & VALVE SWITCHING AT SETPOINT + 0.2C
    # -------------------------------------------------------------------------
    def test_heating_mode_room_cold_3_readings_switches_to_cooling_valve_at_setpoint(self):
        piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING

        # Setpoint = 28.0C, Room = 23.0C (<= 27.8C), Main = 24.0C (not yet met)
        # 1st & 2nd readings: debounced
        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=24.0, setpoint=28.0, room_temp=23.0)
            self.assertIsNone(piUtils._active_thermal_system)
            self.assertEqual(piUtils.heatingValvePosition, 0)

        # 3rd consecutive reading: Heating system activates -> Heating valve OPEN (100%), Cooling valve CLOSED (0%)
        piUtils.applyTemperatureControl(temperature=24.0, setpoint=28.0, room_temp=23.0)
        self.assertEqual(piUtils._active_thermal_system, "heating")
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertTrue(piUtils.peltiersActive)  # Peltiers always enabled

        # While warming up below setpoint + 0.2 (27.6C, 27.9C, 28.0C, 28.1C < 28.2C), heating valve stays OPEN (100%)
        for t in (27.6, 27.9, 28.0, 28.1):
            piUtils.applyTemperatureControl(temperature=t, setpoint=28.0, room_temp=23.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)

        # Once setpoint + 0.2 (28.2C) is reached -> switches IMMEDIATELY to COOLING valve OPEN (100%) continuously
        piUtils.applyTemperatureControl(temperature=28.2, setpoint=28.0, room_temp=23.0)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils._active_temp_control_mode, "heating_standby")

        # Stays on cooling valve while main tank cools above setpoint - 0.2 (27.8C)
        for t in (27.95, 27.9, 27.85):
            piUtils.applyTemperatureControl(temperature=t, setpoint=28.0, room_temp=23.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 100)

        # Reaches <= setpoint - 0.2 (27.8C): requires 3 consecutive readings before switching back to heating valve
        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=27.8, setpoint=28.0, room_temp=23.0)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 100)

        piUtils.applyTemperatureControl(temperature=27.8, setpoint=28.0, room_temp=23.0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils._active_temp_control_mode, "heating")

    # -------------------------------------------------------------------------
    # 5. ROOM TEMP DRIVES COOLING SYSTEM MODE & VALVE SWITCHING AT -0.5C
    # -------------------------------------------------------------------------
    def test_cooling_mode_room_warm_3_readings_switches_to_heating_valve_at_minus_0_5(self):
        piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING

        # Setpoint = 25.0C, Room = 30.0C (>= 25.5C), Main = 28.0C (not yet met)
        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=28.0, setpoint=25.0, room_temp=30.0)
            self.assertIsNone(piUtils._active_thermal_system)

        # 3rd consecutive reading: Cooling system activates -> Cooling valve OPEN (100%), Heating valve CLOSED (0%)
        piUtils.applyTemperatureControl(temperature=28.0, setpoint=25.0, room_temp=30.0)
        self.assertEqual(piUtils._active_thermal_system, "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertTrue(piUtils.peltiersActive)
        self.assertFalse(piUtils.heaterActive)

        # Continues cooling through setpoint (25.0C) down to 24.6C (> 24.5C)
        for t in (26.0, 25.0, 24.6):
            piUtils.applyTemperatureControl(temperature=t, setpoint=25.0, room_temp=30.0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)

        # Once -0.5 from setpoint (24.5C) is reached -> switches IMMEDIATELY to HEATING valve OPEN (100%) continuously
        piUtils.applyTemperatureControl(temperature=24.5, setpoint=25.0, room_temp=30.0)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils._active_temp_control_mode, "cooling_standby")
        self.assertFalse(piUtils.heaterActive)

        # Stays on heating valve while warming back up below setpoint + 0.2 (25.2C)
        for t in (24.8, 25.0, 25.15):
            piUtils.applyTemperatureControl(temperature=t, setpoint=25.0, room_temp=30.0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertEqual(piUtils.heatingValvePosition, 100)

        # Reaches >= setpoint + 0.2 (25.2C) for 3 consecutive readings -> switches back to cooling valve
        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=25.2, setpoint=25.0, room_temp=30.0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertEqual(piUtils.heatingValvePosition, 100)

        piUtils.applyTemperatureControl(temperature=25.2, setpoint=25.0, room_temp=30.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertEqual(piUtils._active_temp_control_mode, "cooling")

    def test_neutral_room_fallback_enables_valves_at_plus_minus_0_2c(self):
        piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING

        # Within +-0.2C (25.85C / 26.15C vs 26.0C) with neutral room (26.0C) -> no thermal system triggered
        for t in (25.85, 26.15):
            piUtils.applyTemperatureControl(temperature=t, setpoint=26.0, room_temp=26.0)
            self.assertIsNone(piUtils._active_thermal_system)

        # 3 consecutive readings at <= setpoint - 0.2 (25.8C) -> enables heating valve (100%)
        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=25.8, setpoint=26.0, room_temp=26.0)
            self.assertIsNone(piUtils._active_thermal_system)
        piUtils.applyTemperatureControl(temperature=25.8, setpoint=26.0, room_temp=26.0)
        self.assertEqual(piUtils._active_thermal_system, "heating")
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)

        # 3 consecutive readings at >= setpoint + 0.2 (26.2C) with neutral room -> switches to cooling valve (100%)
        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=26.2, setpoint=26.0, room_temp=26.0)
            self.assertEqual(piUtils._active_thermal_system, "heating")
        piUtils.applyTemperatureControl(temperature=26.2, setpoint=26.0, room_temp=26.0)
        self.assertEqual(piUtils._active_thermal_system, "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

    def test_setpoint_35_waits_for_35_2_before_triggering_cooling_valve(self):
        """
        With setpoint = 35.0C, cooling valve must wait until main tank temperature reaches >= 35.2C
        in both heating mode (cold room) and cooling mode (warm room).
        """
        piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING

        # 1. Heating mode (room 28.0C <= 34.8C): heats up through 35.0C and 35.1C without opening cooling valve
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=34.0, setpoint=35.0, room_temp=28.0)
        self.assertEqual(piUtils._active_thermal_system, "heating")
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)

        for t in (34.9, 35.0, 35.1, 35.19):
            piUtils.applyTemperatureControl(temperature=t, setpoint=35.0, room_temp=28.0)
            self.assertEqual(piUtils.heatingValvePosition, 100, f"Heating valve should stay open at {t}C")
            self.assertEqual(piUtils.coolingValvePosition, 0, f"Cooling valve must not trigger at {t}C")

        # At 35.2C -> cooling valve triggers
        piUtils.applyTemperatureControl(temperature=35.2, setpoint=35.0, room_temp=28.0)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils._active_temp_control_mode, "heating_standby")

        # 2. Cooling mode first entry (room 36.0C >= 35.2C) while main tank is 35.0C (< 35.2C):
        # Must NOT trigger cooling valve yet; waits for 3 consecutive readings >= 35.2C
        piUtils.reset_temperature_control_state()
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=35.0, setpoint=35.0, room_temp=36.0)
        self.assertEqual(piUtils._active_thermal_system, "cooling")
        self.assertEqual(piUtils._active_temp_control_mode, "cooling_standby")
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils.heatingValvePosition, 100)

        piUtils.applyTemperatureControl(temperature=35.1, setpoint=35.0, room_temp=36.0)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils.heatingValvePosition, 100)

        for _ in range(2):
            piUtils.applyTemperatureControl(temperature=35.2, setpoint=35.0, room_temp=36.0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
        piUtils.applyTemperatureControl(temperature=35.2, setpoint=35.0, room_temp=36.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertEqual(piUtils._active_temp_control_mode, "cooling")

    # -------------------------------------------------------------------------
    # 6. IMMERSION HEATER RULES (+6C, 38C HARD CUTOFF, VALVE CLOSED INTERLOCK)
    # -------------------------------------------------------------------------
    def test_immersion_heater_plus_6c_38c_cutoff_and_heating_valve_closed_interlock(self):
        piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING
        piUtils._active_thermal_system = "heating"
        piUtils.setHeatingValvePosition(0)

        # Main setpoint = 26.0C -> target = 32.0C (< 38.0C)
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0), 32.0)

        # 1st & 2nd readings below 32.0C -> debounced (OFF)
        for _ in range(2):
            piUtils.applyHeatingTankControl(heating_tank_temp=31.9, main_temp_setpoint=26.0)
            self.assertFalse(piUtils.heaterActive)

        # 3rd consecutive reading below 32.0C with heating valve closed -> ON
        piUtils.applyHeatingTankControl(heating_tank_temp=31.9, main_temp_setpoint=26.0)
        self.assertTrue(piUtils.heaterActive)

        # Reaches 32.0C -> turns OFF immediately
        piUtils.applyHeatingTankControl(heating_tank_temp=32.0, main_temp_setpoint=26.0)
        self.assertFalse(piUtils.heaterActive)

        # High main setpoint = 34.0C -> +6C = 40.0C, capped at 38.0C cutoff!
        self.assertEqual(piUtils.get_heating_tank_target_temp(34.0), 38.0)
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=37.9, main_temp_setpoint=34.0)
        self.assertTrue(piUtils.heaterActive)

        # Reaching 38.0C disables heater IMMEDIATELY (ensuring heating tank never exceeds 40C)
        piUtils.applyHeatingTankControl(heating_tank_temp=38.0, main_temp_setpoint=34.0)
        self.assertFalse(piUtils.heaterActive)

        # Turn heater ON again while valve is closed, then open heating valve -> heater turns OFF immediately
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=30.0, main_temp_setpoint=26.0)
        self.assertTrue(piUtils.heaterActive)

        piUtils.setHeatingValvePosition(100)
        self.assertFalse(piUtils.heaterActive)

        # While heating valve is OPEN, heater CANNOT turn on even after 5 low readings or direct relay call
        for _ in range(5):
            piUtils.applyHeatingTankControl(heating_tank_temp=25.0, main_temp_setpoint=26.0)
            self.assertFalse(piUtils.heaterActive)
        piUtils._set_heater_relay(True)
        self.assertFalse(piUtils.heaterActive)

        # In COOLING mode with main tank < setpoint - 0.5C (even when room is hot),
        # heater MUST still maintain +6C (32.0C) while heating valve is closed
        piUtils.setHeatingValvePosition(0)
        piUtils._active_thermal_system = "cooling"
        for _ in range(2):
            piUtils.applyHeatingTankControl(
                heating_tank_temp=31.5, main_temp_setpoint=26.0, main_temp=24.0, room_temp=30.0
            )
            self.assertFalse(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(
            heating_tank_temp=31.5, main_temp_setpoint=26.0, main_temp=24.0, room_temp=30.0
        )
        self.assertTrue(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(
            heating_tank_temp=32.0, main_temp_setpoint=26.0, main_temp=24.0, room_temp=30.0
        )
        self.assertFalse(piUtils.heaterActive)

        # Explicitly disabling heater via heating_enabled=False still blocks it
        for _ in range(4):
            piUtils.applyHeatingTankControl(
                heating_tank_temp=22.0, main_temp_setpoint=26.0, heating_enabled=False
            )
            self.assertFalse(piUtils.heaterActive)

    def test_tiered_heating_tank_targets_and_room_0_2c_threshold(self):
        # 1. Target calculation across all 3 tiers and 38C hard cap
        # Tier 1: main_temp < setpoint - 0.5C -> +6C regardless of room temp
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0, main_temp=25.4, room_temp=31.0), 32.0)
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0, main_temp=25.4, room_temp=20.0), 32.0)
        self.assertEqual(piUtils.get_heating_tank_target_temp(34.0, main_temp=30.0, room_temp=36.0), 38.0)

        # Tier 2: main_temp >= setpoint - 0.5C AND room_temp <= setpoint - 0.2C -> +2C
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0, main_temp=25.5, room_temp=25.8), 28.0)
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0, main_temp=28.0, room_temp=24.0), 28.0)
        self.assertEqual(piUtils.get_heating_tank_target_temp(37.0, main_temp=36.5, room_temp=35.0), 38.0)

        # Tier 3: main_temp >= setpoint - 0.5C AND room_temp > setpoint - 0.2C -> setpoint floor
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0, main_temp=25.5, room_temp=25.9), 26.0)
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0, main_temp=26.0, room_temp=26.2), 26.0)
        self.assertEqual(piUtils.get_heating_tank_target_temp(26.0, main_temp=29.0, room_temp=30.0), 26.0)

        # 2. Room temp +-0.2C threshold in applyTemperatureControl
        piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING
        # Within +-0.2C (25.9C / 26.1C vs 26.0C) with main tank at setpoint -> does NOT trigger room counters
        for rt in (25.9, 26.1, 25.85, 26.15):
            piUtils.applyTemperatureControl(temperature=26.0, setpoint=26.0, room_temp=rt)
            self.assertIsNone(piUtils._active_thermal_system)
            self.assertEqual(piUtils._room_consecutive_cold, 0)
            self.assertEqual(piUtils._room_consecutive_warm, 0)

        # Exactly -0.2C (25.8C) for 3 readings -> Heating system activates
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=26.0, setpoint=26.0, room_temp=25.8)
        self.assertEqual(piUtils._active_thermal_system, "heating")

        # Exactly +0.2C (26.2C) for 3 readings -> Cooling system activates
        for _ in range(3):
            piUtils.applyTemperatureControl(temperature=26.0, setpoint=26.0, room_temp=26.2)
        self.assertEqual(piUtils._active_thermal_system, "cooling")

        # 3. Runtime heater behavior in Tier 2 (+2C) and Tier 3 (>= setpoint) with valve closed
        piUtils.setHeatingValvePosition(0)
        # Tier 2: main_temp=25.5 (>= 25.5), room_temp=25.8 (<= 25.8) -> target = 28.0C
        for _ in range(3):
            piUtils.applyHeatingTankControl(
                heating_tank_temp=27.9, main_temp_setpoint=26.0, main_temp=25.5, room_temp=25.8
            )
        self.assertTrue(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(
            heating_tank_temp=28.0, main_temp_setpoint=26.0, main_temp=25.5, room_temp=25.8
        )
        self.assertFalse(piUtils.heaterActive)

        # Tier 3: main_temp=28.0 (>= 25.5), room_temp=30.0 (>= 26.2) -> target = 26.0C
        for _ in range(3):
            piUtils.applyHeatingTankControl(
                heating_tank_temp=25.9, main_temp_setpoint=26.0, main_temp=28.0, room_temp=30.0
            )
        self.assertTrue(piUtils.heaterActive)
        piUtils.applyHeatingTankControl(
            heating_tank_temp=26.0, main_temp_setpoint=26.0, main_temp=28.0, room_temp=30.0
        )
        self.assertFalse(piUtils.heaterActive)

    def test_startup_tiered_warmup_hot_room_cold_main_and_warm_main_tiers(self):
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        orig_start = dict(routes.IS_SYSTEM_START)
        try:
            # Case A: main_temp < setpoint - 0.5C even with HOT room (32C) -> warms heating tank to +6C (34C)
            update_control_settings({"temperature_setpoint": 28.0, "dissolved_oxygen_setpoint": 7.2})
            create_sensor_reading({
                "temperature": 24.0,
                "room_temperature": 32.0,
                "heating_tank_temperature": 30.0,
                "dissolved_oxygen": 1.16,
                "salinity": 0.85,
                "ph": 1.60,
            })
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=24.0, temp_setpoint=28.0, room_temp=32.0,
                    heating_tank_temp=30.0, do_level=7.2, do_setpoint=7.2,
                )
            self.assertTrue(piUtils.heaterActive)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=24.0, temp_setpoint=28.0, room_temp=32.0,
                    heating_tank_temp=34.0, do_level=7.2, do_setpoint=7.2,
                )
            self.assertFalse(piUtils.heaterActive)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

            # Case B: main_temp >= setpoint - 0.5C & cold room (<= setpoint - 0.2C) -> warms to +2C (30C)
            create_sensor_reading({
                "temperature": 27.6,
                "room_temperature": 24.0,
                "heating_tank_temperature": 29.0,
                "dissolved_oxygen": 1.16,
                "salinity": 0.85,
                "ph": 1.60,
            })
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=27.6, temp_setpoint=28.0, room_temp=24.0,
                    heating_tank_temp=29.0, do_level=7.2, do_setpoint=7.2,
                )
            self.assertTrue(piUtils.heaterActive)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=27.6, temp_setpoint=28.0, room_temp=24.0,
                    heating_tank_temp=30.0, do_level=7.2, do_setpoint=7.2,
                )
            self.assertFalse(piUtils.heaterActive)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

            # Case C: main_temp >= setpoint - 0.5C & warm room (>= setpoint + 0.2C) & ht < setpoint -> warms to setpoint (28C)
            create_sensor_reading({
                "temperature": 29.0,
                "room_temperature": 31.0,
                "heating_tank_temperature": 26.0,
                "dissolved_oxygen": 1.16,
                "salinity": 0.85,
                "ph": 1.60,
            })
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=29.0, temp_setpoint=28.0, room_temp=31.0,
                    heating_tank_temp=26.0, do_level=7.2, do_setpoint=7.2,
                )
            self.assertTrue(piUtils.heaterActive)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=29.0, temp_setpoint=28.0, room_temp=31.0,
                    heating_tank_temp=28.0, do_level=7.2, do_setpoint=7.2,
                )
            self.assertFalse(piUtils.heaterActive)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
        finally:
            routes.SETPOINT_ADJUSTING.update(orig_adj)
            routes.IS_SYSTEM_START.update(orig_start)

    # -------------------------------------------------------------------------
    # 7. 50s OPEN / 90s REFILL CYCLE APPLIES TO BOTH ACTIVE & SWITCHED OPPOSITE VALVE
    # -------------------------------------------------------------------------
    def test_refill_cycle_runs_for_switched_opposite_valve_too(self):
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.08
        piUtils.PUMP_REFILL_DURATION = 0.08
        try:
            piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING
            # Activate heating mode (room 22C, setpoint 28C), main tank reaches cooling trigger 28.2C -> cooling valve opens continuously
            for _ in range(3):
                piUtils.applyTemperatureControl(temperature=28.2, setpoint=28.0, room_temp=22.0)
            self.assertEqual(piUtils._active_thermal_system, "heating")
            self.assertEqual(piUtils._active_temp_control_mode, "heating_standby")
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # After 50s (0.08s), cooling valve closes (0%) and cooling pump turns ON for refill
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive and piUtils.coolingValvePosition == 0))
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # After 90s (0.08s) refill, cooling pump turns OFF and cooling valve reopens (100%)
            self.assertTrue(self.wait_for(lambda: (not piUtils.coolingPumpActive) and piUtils.coolingValvePosition == 100))
            self.assertEqual(piUtils.heatingValvePosition, 0)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill

    # -------------------------------------------------------------------------
    # 8. STARTUP HEATING TANK ADJUSTING ONLY WHEN INITIAL SETTINGS REQUIRE HEATING
    # -------------------------------------------------------------------------
    def test_startup_skips_heating_tank_adjusting_when_cooling_is_required(self):
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        orig_start = dict(routes.IS_SYSTEM_START)
        try:
            update_control_settings({"temperature_setpoint": 25.0, "dissolved_oxygen_setpoint": 7.2})
            create_sensor_reading({
                "temperature": 28.0,
                "room_temperature": 30.0,
                "heating_tank_temperature": 26.0,
                "dissolved_oxygen": 1.16,
                "salinity": 0.85,
                "ph": 1.60,
            })

            piUtils.begin_initial_startup(self.app)
            # Initial settings require COOLING -> heating tank adjusting is SKIPPED immediately!
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertFalse(piUtils._heating_tank_adjusting)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertTrue(piUtils.peltiersActive)
            self.assertFalse(piUtils.heaterActive)

            # Valves can immediately operate for cooling (3 readings -> cooling valve opens)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=28.0,
                    temp_setpoint=25.0,
                    room_temp=30.0,
                    heating_tank_temp=26.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertFalse(piUtils.heaterActive)
        finally:
            routes.SETPOINT_ADJUSTING.update(orig_adj)
            routes.IS_SYSTEM_START.update(orig_start)

    def test_startup_runs_heating_tank_adjusting_when_heating_is_required(self):
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        orig_start = dict(routes.IS_SYSTEM_START)
        try:
            update_control_settings({"temperature_setpoint": 28.0, "dissolved_oxygen_setpoint": 7.2})
            create_sensor_reading({
                "temperature": 23.0,
                "room_temperature": 22.0,
                "heating_tank_temperature": 25.0,
                "dissolved_oxygen": 1.16,
                "salinity": 0.85,
                "ph": 1.60,
            })

            piUtils.begin_initial_startup(self.app)
            # Initial settings require HEATING and heating tank (25C) < 28+6 (34C) -> heating tank adjusts first!
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertFalse(piUtils._startup_heating_tank_ready)
            self.assertTrue(piUtils._heating_tank_adjusting)
            self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # 3 low readings (< 34.0C) enable immersion heater while valves stay closed
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=23.0,
                    temp_setpoint=28.0,
                    room_temp=22.0,
                    heating_tank_temp=25.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertTrue(piUtils.heaterActive)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # Heating tank reaches 34.0C (28 + 6) -> heater disables immediately; 3 readings clear startup warmup
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=23.0,
                    temp_setpoint=28.0,
                    room_temp=22.0,
                    heating_tank_temp=34.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                routes.update_adjusting_state_for_reading(
                    {"temperature": 23.0, "room_temperature": 22.0, "heating_tank_temperature": 34.0, "dissolved_oxygen": 7.2},
                    targets={"temperature_setpoint": 28.0, "dissolved_oxygen_setpoint": 7.2},
                )
                self.assertFalse(piUtils.heaterActive)

            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

            # Now main tank adjustment opens heating valve after 3 cold room readings
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=23.0,
                    temp_setpoint=28.0,
                    room_temp=22.0,
                    heating_tank_temp=34.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertFalse(piUtils.heaterActive)
        finally:
            routes.SETPOINT_ADJUSTING.update(orig_adj)
            routes.IS_SYSTEM_START.update(orig_start)


if __name__ == "__main__":
    unittest.main()
