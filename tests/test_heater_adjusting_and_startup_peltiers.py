import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app
from app.config import Config
import app.api.piUtils as piUtils
import app.api.routes as routes


class TestHeaterAdjustingAndStartupPeltiers(unittest.TestCase):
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
        piUtils.heatingTankSetpoint = 40.0

    def tearDown(self):
        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()
        self.app_context.pop()
        self.tmpdir.cleanup()

    # -------------------------------------------------------------------------
    # 1. HEATER ADJUSTING PHASE: TURNS ON BELOW -2.0C, TURNS OFF AT -2.0C,
    #    CLEARS ADJUSTING AND CONTINUES SYSTEM OPERATIONS WITHIN 2.0C THRESHOLD
    # -------------------------------------------------------------------------
    def test_startup_adjusting_turns_heater_off_at_minus_2c_and_continues_operations(self):
        """
        During initial startup adjusting phase:
        - Heater activates after 3 consecutive readings < setpoint - 2.0C (e.g. < 38.0C for 40.0C).
        - Heater turns OFF immediately upon reaching setpoint - 2.0C (38.0C), NOT heating up to -0.5C.
        - Once within the 2.0C threshold (>= 38.0C) for 3 consecutive readings, adjusting clears
          (_heating_tank_adjusting=False, _startup_heating_tank_ready=True, SETPOINT_ADJUSTING=False)
          and startup transitions to STARTUP_PHASE_MAIN_ADJUST to continue system operations.
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        orig_streak = dict(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK)
        try:
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertTrue(piUtils._heating_tank_adjusting)
            self.assertEqual(piUtils.HEATING_TANK_TEMP_TOLERANCE, 2.0)
            self.assertEqual(piUtils.HEATING_TANK_ADJUSTING_TOLERANCE, 2.0)
            self.assertEqual(piUtils.HEATING_TANK_OPTIMAL_TOLERANCE, 2.0)

            targets = {
                "temperature_setpoint": 26.0,
                "heating_tank_setpoint": 40.0,
                "dissolved_oxygen_setpoint": 7.2,
            }

            # 1st & 2nd readings at 37.9C (< 38.0C) -> debounce waiting
            for _ in range(2):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    secondary_temp=22.0,
                    heating_tank_temp=37.9,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                routes.update_adjusting_state_for_reading(
                    {"temperature": 22.0, "heating_tank_temperature": 37.9, "dissolved_oxygen": 7.2},
                    targets=targets,
                )
                self.assertFalse(piUtils.heaterActive)
                self.assertEqual(piUtils.heatingValvePosition, 0)
                self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

            # 3rd consecutive reading at 37.9C -> heater turns ON, valves stay closed
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=37.9,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {"temperature": 22.0, "heating_tank_temperature": 37.9, "dissolved_oxygen": 7.2},
                targets=targets,
            )
            self.assertTrue(piUtils.heaterActive)
            self.assertTrue(piUtils._heating_tank_adjusting)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

            # Reaches 38.0C (setpoint - 2.0C) -> heater turns OFF immediately (does NOT heat to -0.5C!)
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                secondary_temp=22.0,
                heating_tank_temp=38.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {"temperature": 22.0, "heating_tank_temperature": 38.0, "dissolved_oxygen": 7.2},
                targets=targets,
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._heating_tank_adjusting)

            # 2nd and 3rd readings within 2.0C threshold (38.0C, 38.5C) -> heater stays OFF,
            # adjusting clears and startup transitions to MAIN_ADJUST to continue system operations
            for temp_val in (38.0, 38.5):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    secondary_temp=22.0,
                    heating_tank_temp=temp_val,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                routes.update_adjusting_state_for_reading(
                    {"temperature": 22.0, "heating_tank_temperature": temp_val, "dissolved_oxygen": 7.2},
                    targets=targets,
                )
                self.assertFalse(piUtils.heaterActive)

            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])

            # Main tank operations now proceed normally (3 low main tank readings open heating valve)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    secondary_temp=22.0,
                    heating_tank_temp=38.5,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertFalse(piUtils.heaterActive)

            # Drops below 38.0C (37.9C) for 3 consecutive readings -> turns back ON
            for _ in range(2):
                piUtils.applyHeatingTankControl(heating_tank_temp=37.9, setpoint=40.0)
                self.assertFalse(piUtils.heaterActive)
            piUtils.applyHeatingTankControl(heating_tank_temp=37.9, setpoint=40.0)
            self.assertTrue(piUtils.heaterActive)

            # Turns OFF immediately at >= 38.0C (2.0C threshold)
            piUtils.applyHeatingTankControl(heating_tank_temp=38.0, setpoint=40.0)
            self.assertFalse(piUtils.heaterActive)
        finally:
            piUtils.cancel_pump_timers()
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)
            routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK.update(orig_streak)

    def test_setpoint_change_adjusting_uses_2c_threshold_and_skips_adjusting_when_within_2c(self):
        """
        When the user updates heating_tank_setpoint:
        - If current tank temp is already within 2.0C (e.g. 33.0C or 33.5C for 35.0C setpoint),
          heater must NOT turn on and SETPOINT_ADJUSTING['heating_tank_temperature'] is False.
        - If current tank temp is below setpoint - 2.0C (e.g. 32.5C for 35.0C), heater activates
          after 3 readings, turns OFF immediately at 33.0C (-2.0C), and clears adjusting after
          3 readings within 2.0C.
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        orig_streak = dict(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK)
        try:
            self.client.post("/api/controls/sliders", json={"temperature_setpoint": 26.0})

            # Case 1: Tank already at 33.5C (within 2.0C of 35.0C) -> NOT adjusting, heater stays OFF
            with patch.object(
                routes,
                "get_latest_reading",
                return_value={"temperature": 26.0, "heating_tank_temperature": 33.5, "dissolved_oxygen": 7.2},
            ):
                res = self.client.post("/api/controls/sliders", json={"heating_tank_setpoint": 35.0})
                self.assertEqual(res.status_code, 200)
                self.assertFalse(res.get_json()["adjusting_state"]["heating_tank_temperature"])

            for _ in range(4):
                piUtils.applyHeatingTankControl(heating_tank_temp=33.5, setpoint=35.0)
                self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._heating_tank_adjusting)

            # Case 2: Tank at 32.5C (< 35.0 - 2.0 = 33.0C) when raising setpoint to 36.0C -> Adjusting!
            with patch.object(
                routes,
                "get_latest_reading",
                return_value={"temperature": 26.0, "heating_tank_temperature": 32.5, "dissolved_oxygen": 7.2},
            ):
                res = self.client.post("/api/controls/sliders", json={"heating_tank_setpoint": 36.0})
                self.assertEqual(res.status_code, 200)
                self.assertTrue(res.get_json()["adjusting_state"]["heating_tank_temperature"])

            # 3 readings below 34.0C (36.0 - 2.0) turn heater ON
            piUtils.applyHeatingTankControl(heating_tank_temp=32.5, setpoint=36.0)
            piUtils.applyHeatingTankControl(heating_tank_temp=33.0, setpoint=36.0)
            self.assertFalse(piUtils.heaterActive)
            piUtils.applyHeatingTankControl(heating_tank_temp=33.9, setpoint=36.0)
            self.assertTrue(piUtils.heaterActive)

            # Reaches 34.0C (setpoint - 2.0C) -> turns OFF immediately and exits heater adjusting phase
            piUtils.applyHeatingTankControl(heating_tank_temp=34.0, setpoint=36.0)
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._heating_tank_adjusting)

            # 3 readings at 34.0C clear SETPOINT_ADJUSTING
            for _ in range(3):
                routes.update_adjusting_state_for_reading(
                    {"heating_tank_temperature": 34.0},
                    targets={"heating_tank_setpoint": 36.0},
                )
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
        finally:
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)
            routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK.update(orig_streak)

    def test_adjusting_does_not_enable_heater_when_already_within_2c_of_setpoint(self):
        """
        If heating tank is already >= setpoint - 2.0C (e.g. 38.0C or 38.5C for 40.0C setpoint),
        heater must NOT turn on during adjusting phase and adjusting clears.
        """
        piUtils.set_heating_tank_setpoint(40.0)
        self.assertTrue(piUtils._heating_tank_adjusting)

        for temp_val in (38.0, 38.5, 39.0):
            piUtils.applyHeatingTankControl(heating_tank_temp=temp_val, setpoint=40.0)
            self.assertFalse(piUtils.heaterActive)
        self.assertFalse(piUtils._heating_tank_adjusting)

    def test_maintenance_mode_preserves_heating_tank_adjusting_state(self):
        """Entering and exiting regular maintenance mode preserves _heating_tank_adjusting."""
        piUtils.set_heating_tank_setpoint(40.0)
        self.assertTrue(piUtils._heating_tank_adjusting)

        piUtils.enter_maintenance_mode()
        piUtils.exit_maintenance_mode()
        self.assertTrue(piUtils._heating_tank_adjusting)

        # Heats below -2.0C (37.5C) and turns OFF immediately at -2.0C (38.0C) after leaving maintenance mode
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=37.5, setpoint=40.0)
        self.assertTrue(piUtils.heaterActive)

        piUtils.applyHeatingTankControl(heating_tank_temp=38.0, setpoint=40.0)
        self.assertFalse(piUtils.heaterActive)
        self.assertFalse(piUtils._heating_tank_adjusting)

    # -------------------------------------------------------------------------
    # 2. INITIAL STARTUP: PELTIERS TURNED ON BY DEFAULT
    # -------------------------------------------------------------------------
    def test_initial_startup_turns_on_peltiers_by_default_and_keeps_them_on_through_normal_mode(self):
        """
        During initial startup (initialize_system_for_startup -> initial maintenance mode):
        - All 8 cooling peltiers are turned ON by default (peltiersActive=True,
          maintenance component peltiers=True, thermal indicator cooler_on=True,
          and GPIO.LOW on all 8 PELTIER_PINS on RPi).
        - User can manually toggle them OFF in startup maintenance mode.
        - Exiting initial startup maintenance mode ("Return to Normal Mode") keeps
          all 8 peltiers ON continuously (and without toggling them OFF->ON when
          they were left ON).
        """
        mock_gpio = MagicMock()
        mock_gpio.HIGH = 1
        mock_gpio.LOW = 0

        with patch.object(piUtils, "isRpiPresent", True), patch.object(piUtils, "GPIO", mock_gpio):
            state = piUtils.initialize_system_for_startup(self.app)

            self.assertTrue(state["active"])
            self.assertTrue(state["startup_maintenance"])
            self.assertTrue(state["components"]["peltiers"])
            self.assertTrue(piUtils.peltiersActive)
            self.assertTrue(piUtils.get_thermal_indicator_state()["cooler_on"])

            # Every peltier GPIO pin must have been set LOW (Active-LOW ON)
            for pin in piUtils.PELTIER_PINS:
                mock_gpio.output.assert_any_call(pin, mock_gpio.LOW)

            # GET /api/maintenance reports peltiers=True
            res = self.client.get("/api/maintenance")
            self.assertEqual(res.status_code, 200)
            self.assertTrue(res.get_json()["components"]["peltiers"])

            # Exiting startup maintenance mode while peltiers are ON must NOT pulse them HIGH (OFF)
            mock_gpio.output.reset_mock()
            try:
                res_exit = self.client.post("/api/maintenance/mode", json={"active": False})
                self.assertEqual(res_exit.status_code, 200)
                self.assertFalse(res_exit.get_json()["active"])
                self.assertTrue(piUtils.peltiersActive)
                self.assertTrue(piUtils._peltiers_always_on)
                self.assertTrue(piUtils.get_thermal_indicator_state()["cooler_on"])
                for pin in piUtils.PELTIER_PINS:
                    mock_gpio.output.assert_any_call(pin, mock_gpio.LOW)
                    self.assertNotIn(
                        unittest.mock.call(pin, mock_gpio.HIGH),
                        mock_gpio.output.call_args_list,
                        f"Peltier pin {pin} should not glitch OFF when exiting startup maintenance",
                    )
            finally:
                piUtils.cancel_pump_timers()

    def test_initial_startup_peltiers_can_be_toggled_off_manually_and_re_enabled_on_normal_mode(self):
        """
        While in initial startup maintenance mode, operator can manually toggle peltiers OFF,
        and returning to normal mode turns them back ON with _peltiers_always_on=True.
        """
        state = piUtils.initialize_system_for_startup(self.app)
        self.assertTrue(state["components"]["peltiers"])

        # Manually toggle OFF during startup maintenance
        res_off = self.client.post(
            "/api/maintenance/component",
            json={"component": "peltiers", "state": False},
        )
        self.assertEqual(res_off.status_code, 200)
        self.assertFalse(res_off.get_json()["components"]["peltiers"])
        self.assertFalse(piUtils.get_thermal_indicator_state()["cooler_on"])

        # Return to Normal Mode -> peltiers turn back ON
        try:
            res_exit = self.client.post("/api/maintenance/mode", json={"active": False})
            self.assertEqual(res_exit.status_code, 200)
            self.assertTrue(piUtils.peltiersActive)
            self.assertTrue(piUtils._peltiers_always_on)
            self.assertTrue(piUtils.get_thermal_indicator_state()["cooler_on"])
        finally:
            piUtils.cancel_pump_timers()

    def test_maintenance_js_default_peltiers_is_true(self):
        js_code = (ROOT / "app" / "static" / "js" / "maintenance.js").read_text()
        self.assertIn("peltiers: true", js_code)

    # -------------------------------------------------------------------------
    # 3. START ADJUSTING: HEATING TANK TEMP > SETPOINT SKIPS ADJUSTING & RUNS NORMALLY
    # -------------------------------------------------------------------------
    def test_startup_skips_heating_tank_adjusting_when_temp_exceeds_setpoint(self):
        """
        If at initial startup the heating tank temperature is already greater than the
        setpoint (e.g. 42.0C > 40.0C):
        - Do not label it as adjusting anymore (_heating_tank_adjusting=False,
          _startup_heating_tank_ready=True, SETPOINT_ADJUSTING=False).
        - Continue immediately with normal execution (main tank control runs on the
          very first tick without waiting in STARTUP_PHASE_HEATING_TANK_ADJUST).
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        try:
            # Case A: Main tank & DO already within range -> transitions straight to RUNNING on tick 1
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertTrue(routes.IS_SYSTEM_START["heating_tank_temperature"])

            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                secondary_temp=26.0,
                heating_tank_temp=42.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {"temperature": 26.0, "heating_tank_temperature": 42.0, "dissolved_oxygen": 7.2},
                targets={
                    "temperature_setpoint": 26.0,
                    "heating_tank_setpoint": 40.0,
                    "dissolved_oxygen_setpoint": 7.2,
                },
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._heating_tank_adjusting)
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertTrue(piUtils._startup_main_temp_ready)
            self.assertTrue(piUtils._startup_do_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_RUNNING)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])

            # Case B: Main tank needs cooling (30C vs 26C) -> begins main tank regulation on tick 1
            piUtils.cancel_pump_timers()
            piUtils.begin_initial_startup(self.app)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=30.0,
                    temp_setpoint=26.0,
                    secondary_temp=29.0,
                    heating_tank_temp=42.0,
                    heating_tank_setpoint=40.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertFalse(piUtils.heaterActive)
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
        finally:
            piUtils.cancel_pump_timers()
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)

    def test_exiting_startup_maintenance_clears_adjusting_when_heating_tank_within_2c_threshold(self):
        """
        When exiting initial startup maintenance mode, if the latest heating tank
        temperature is already within the 2.0C threshold (e.g. 38.0C or 38.5C for 40.0C setpoint),
        SETPOINT_ADJUSTING['heating_tank_temperature'] starts as False.
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        try:
            for ht_temp in (38.0, 38.5, 40.0):
                piUtils.initialize_system_for_startup(self.app)
                sliders = {
                    "temperature_setpoint": 26.0,
                    "heating_tank_setpoint": 40.0,
                    "dissolved_oxygen_setpoint": 7.2,
                    "led_intensity": 1000.0,
                }
                latest = {
                    "temperature": 26.0,
                    "heating_tank_temperature": ht_temp,
                    "dissolved_oxygen": 7.2,
                }
                with patch.object(routes, "get_control_settings", return_value=sliders), \
                     patch.object(routes, "get_latest_reading", return_value=latest):
                    res = self.client.post("/api/maintenance/mode", json={"active": False})
                    self.assertEqual(res.status_code, 200)

                self.assertFalse(
                    routes.SETPOINT_ADJUSTING["heating_tank_temperature"],
                    f"Expected not adjusting at {ht_temp}C for 40.0C setpoint",
                )
                self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])
                piUtils.cancel_pump_timers()
        finally:
            piUtils.cancel_pump_timers()
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)

    def test_exiting_startup_maintenance_clears_adjusting_when_heating_tank_above_setpoint(self):
        """
        When exiting initial startup maintenance mode, if the latest heating tank
        temperature is already > heating_tank_setpoint (e.g. 42.5C > 40.0C),
        SETPOINT_ADJUSTING['heating_tank_temperature'] starts as False.
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        try:
            piUtils.initialize_system_for_startup(self.app)
            sliders = {
                "temperature_setpoint": 26.0,
                "heating_tank_setpoint": 40.0,
                "dissolved_oxygen_setpoint": 7.2,
                "led_intensity": 1000.0,
            }
            latest = {
                "temperature": 26.0,
                "heating_tank_temperature": 42.5,
                "dissolved_oxygen": 7.2,
            }
            with patch.object(routes, "get_control_settings", return_value=sliders), \
                 patch.object(routes, "get_latest_reading", return_value=latest):
                res = self.client.post("/api/maintenance/mode", json={"active": False})
                self.assertEqual(res.status_code, 200)

            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])
        finally:
            piUtils.cancel_pump_timers()
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)

    def test_dashboard_js_does_not_label_heating_tank_adjusting_at_startup_when_above_setpoint(self):
        """
        In dashboard.js, when starting up (is_system_start=true) and heating_tank_temperature
        is greater than heating_tank_setpoint (e.g. 42.0C / 42.5C > 40.0C), the gauge must NOT
        be labeled Adjusting; post-startup setpoint lowering (is_system_start=false) still labels Adjusting.
        """
        js_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeElement(id, attrs = {}) {
  const classes = new Set();
  const styles = {};
  return {
    id,
    dataset: { ...attrs },
    textContent: "",
    innerHTML: "",
    value: attrs.value ?? "",
    min: attrs.min ?? "",
    max: attrs.max ?? "",
    hidden: false,
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
      toArray: () => Array.from(classes),
    },
    style: {
      setProperty: (k, v) => { styles[k] = v; },
      getPropertyValue: (k) => styles[k],
    },
    addEventListener: () => {},
    setAttribute: () => {},
    getAttribute: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

const elementsById = {
  "temperature-value": makeElement("temperature-value"),
  "temperature-status": makeElement("temperature-status"),
  "heating_tank_temperature-value": makeElement("heating_tank_temperature-value"),
  "heating_tank_temperature-status": makeElement("heating_tank_temperature-status"),
};

const gaugesBySelector = {
  '[data-gauge="temperature"]': makeElement("g-temp"),
  '[data-gauge="heating_tank_temperature"]': makeElement("g-ht"),
};

const socketHandlers = {};
const fakeSocket = {
  connected: true,
  on: (event, cb) => { socketHandlers[event] = cb; },
};

const domReadyCallbacks = [];
const sandbox = {
  console,
  setTimeout: () => 0,
  clearTimeout: () => {},
  setInterval: () => 0,
  requestAnimationFrame: (fn) => fn(),
  cancelAnimationFrame: () => {},
  CustomEvent: function (name, opts) { this.type = name; this.detail = opts && opts.detail; },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  fetch: async () => ({ ok: false, json: async () => ({}) }),
  io: () => fakeSocket,
  document: {
    getElementById: (id) => elementsById[id] || null,
    querySelector: (sel) => gaugesBySelector[sel] || null,
    querySelectorAll: () => [],
    addEventListener: (ev, cb) => { if (ev === "DOMContentLoaded") domReadyCallbacks.push(cb); },
    activeElement: null,
  },
  window: {
    HATCHERY_METRICS: {
      temperature: { label: "Temperature", shortLabel: "Temperature", unit: "°C", min: 15, max: 35, decimals: 1 },
      dissolved_oxygen: { label: "Dissolved Oxygen", shortLabel: "DO", unit: "mg/L", min: 0, max: 10, decimals: 1 },
      salinity: { label: "Salinity", shortLabel: "Salinity", unit: "ppt", min: 0, max: 35, decimals: 1 },
      ph: { label: "pH Level", shortLabel: "pH", unit: "", min: 0, max: 14, decimals: 1 },
    },
    dispatchEvent: () => {},
  },
};
sandbox.window.window = sandbox.window;

const code = fs.readFileSync(process.argv[1], "utf8");
vm.runInNewContext(code, sandbox);
domReadyCallbacks.forEach((cb) => cb());

function emitReading(htTemp) {
  socketHandlers.sensor_update({
    timestamp: new Date().toISOString(),
    temperature: 26.0,
    heating_tank_temperature: htTemp,
    dissolved_oxygen: 7.2,
    salinity: 15.0,
    ph: 7.5,
  });
  return elementsById["heating_tank_temperature-status"].textContent;
}

const t0 = Date.now();
// 1. Initial startup with no reading yet: adjusting_state=true, is_system_start=true
socketHandlers.controls_updated({
  sliders: { temperature_setpoint: 26, heating_tank_setpoint: 40 },
  setpoint_times: { temperature: t0, heating_tank_temperature: t0, dissolved_oxygen: t0 },
  is_system_start: { temperature: true, heating_tank_temperature: true, dissolved_oxygen: true },
  adjusting_state: { temperature: false, heating_tank_temperature: true, dissolved_oxygen: false },
});

// First reading is 42.0C (> 40.0C setpoint) -> must NOT be labeled Adjusting!
const statusAt42 = emitReading(42.0);
assert.strictEqual(statusAt42, "Optimal", `Expected Optimal at 42.0C on startup, got ${statusAt42}`);

// 42.5C (>= 2.5C above 40C) -> Warning, not Adjusting
const statusAt42_5 = emitReading(42.5);
assert.strictEqual(statusAt42_5, "Warning", `Expected Warning at 42.5C after startup skip, got ${statusAt42_5}`);

// 2. User later lowers setpoint to 35C (is_system_start=false) while tank is at 39.0C -> STILL Adjusting!
const t1 = t0 + 5000;
socketHandlers.controls_updated({
  sliders: { temperature_setpoint: 26, heating_tank_setpoint: 35 },
  setpoint_times: { temperature: t0, heating_tank_temperature: t1, dissolved_oxygen: t0 },
  is_system_start: { temperature: false, heating_tank_temperature: false, dissolved_oxygen: false },
  adjusting_state: { temperature: false, heating_tank_temperature: true, dissolved_oxygen: false },
});
const statusAfterUserLower = emitReading(39.0);
assert.strictEqual(statusAfterUserLower, "Adjusting", `Expected Adjusting when user lowers setpoint, got ${statusAfterUserLower}`);

console.log(JSON.stringify({ statusAt42, statusAt42_5, statusAfterUserLower }));
"""
        proc = subprocess.run(
            ["node", "-e", js_script, str(ROOT / "app" / "static" / "js" / "dashboard.js")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")
        res = json.loads(proc.stdout)
        self.assertEqual(res["statusAt42"], "Optimal")
        self.assertEqual(res["statusAt42_5"], "Warning")
        self.assertEqual(res["statusAfterUserLower"], "Adjusting")


if __name__ == "__main__":
    unittest.main()
