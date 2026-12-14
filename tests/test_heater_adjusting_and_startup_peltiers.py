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

    def tearDown(self):
        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()
        self.app_context.pop()
        self.tmpdir.cleanup()

    # -------------------------------------------------------------------------
    # 1. CONDITIONAL HEATER ADJUSTING PHASE AT STARTUP (+6C / 38C CAP)
    # -------------------------------------------------------------------------
    def test_startup_adjusting_turns_heater_off_at_derived_target_and_continues_operations(self):
        """
        During initial startup adjusting phase when heating system is required:
        - Target heating tank temp = min(38.0, main_sp + 6.0) (e.g. 32.0C for 26.0C main setpoint).
        - Heater activates after 3 consecutive readings < 32.0C while valves stay closed.
        - Heater turns OFF immediately upon reaching 32.0C.
        - Once >= 32.0C for 3 consecutive readings, startup transitions to STARTUP_PHASE_MAIN_ADJUST
          and main tank heating proceeds (opening heating valve to 100%, keeping heater OFF).
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        orig_streak = dict(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK)
        try:
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertTrue(piUtils._heating_tank_adjusting)
            self.assertEqual(piUtils.get_heating_tank_target_temp(26.0), 32.0)

            targets = {
                "temperature_setpoint": 26.0,
                "dissolved_oxygen_setpoint": 7.2,
            }

            # 1st & 2nd readings at 30.0C (< 32.0C) with cold room (22.0C) -> debounce waiting
            for _ in range(2):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    room_temp=22.0,
                    heating_tank_temp=30.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                routes.update_adjusting_state_for_reading(
                    {"temperature": 22.0, "room_temperature": 22.0, "heating_tank_temperature": 30.0, "dissolved_oxygen": 7.2},
                    targets=targets,
                )
                self.assertFalse(piUtils.heaterActive)
                self.assertEqual(piUtils.heatingValvePosition, 0)
                self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

            # 3rd consecutive reading at 30.0C -> heater turns ON, valves stay closed
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=30.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {"temperature": 22.0, "room_temperature": 22.0, "heating_tank_temperature": 30.0, "dissolved_oxygen": 7.2},
                targets=targets,
            )
            self.assertTrue(piUtils.heaterActive)
            self.assertTrue(piUtils._heating_tank_adjusting)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

            # Reaches 32.0C (main_sp + 6.0C) -> heater turns OFF immediately
            piUtils.run_automated_control_cycle(
                temperature=22.0,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=32.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {"temperature": 22.0, "room_temperature": 22.0, "heating_tank_temperature": 32.0, "dissolved_oxygen": 7.2},
                targets=targets,
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._heating_tank_adjusting)

            # 2nd and 3rd readings >= 32.0C -> heater stays OFF, startup transitions to MAIN_ADJUST
            for temp_val in (32.0, 32.5):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    room_temp=22.0,
                    heating_tank_temp=temp_val,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
                routes.update_adjusting_state_for_reading(
                    {"temperature": 22.0, "room_temperature": 22.0, "heating_tank_temperature": temp_val, "dissolved_oxygen": 7.2},
                    targets=targets,
                )
                self.assertFalse(piUtils.heaterActive)

            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])

            # Main tank operations proceed (3 cold room readings open heating valve; heater stays OFF while valve open)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=22.0,
                    temp_setpoint=26.0,
                    room_temp=22.0,
                    heating_tank_temp=31.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertFalse(piUtils.heaterActive)

            # Once heating valve closes (e.g. during refill or standby), heater can activate below 32.0C after 3 readings
            piUtils.setHeatingValvePosition(0)
            for _ in range(2):
                piUtils.applyHeatingTankControl(heating_tank_temp=31.0, main_temp_setpoint=26.0)
                self.assertFalse(piUtils.heaterActive)
            piUtils.applyHeatingTankControl(heating_tank_temp=31.0, main_temp_setpoint=26.0)
            self.assertTrue(piUtils.heaterActive)

            # Turns OFF immediately at >= 32.0C
            piUtils.applyHeatingTankControl(heating_tank_temp=32.0, main_temp_setpoint=26.0)
            self.assertFalse(piUtils.heaterActive)
        finally:
            piUtils.cancel_pump_timers()
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)
            routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK.update(orig_streak)

    def test_startup_skips_heating_tank_adjusting_when_cooling_is_required(self):
        """
        If initial settings are in cooling mode (main >= setpoint - 0.5, room >= setpoint + 0.2)
        and heating tank is already >= setpoint, heating tank adjusting is skipped immediately
        and cooling proceeds without enabling the heater.
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        orig_streak = dict(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK)
        try:
            piUtils.begin_initial_startup(self.app)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)

            # Room is hot (30.0C >= 26.0 + 0.2), main is 29.0C (>= 25.5C), heating tank is 26.0C (>= setpoint)
            # Tick 1 immediately skips heating tank adjustment and enters MAIN_ADJUST
            piUtils.run_automated_control_cycle(
                temperature=29.0,
                temp_setpoint=26.0,
                room_temp=30.0,
                heating_tank_temp=26.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertFalse(piUtils._heating_tank_adjusting)
            self.assertFalse(piUtils.heaterActive)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

            # 2 more readings -> cooling valve opens 100%, heating valve stays 0%, heater stays OFF
            for _ in range(2):
                piUtils.run_automated_control_cycle(
                    temperature=29.0,
                    temp_setpoint=26.0,
                    room_temp=30.0,
                    heating_tank_temp=26.0,
                    do_level=7.2,
                    do_setpoint=7.2,
                )
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertFalse(piUtils.heaterActive)
        finally:
            piUtils.cancel_pump_timers()
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)
            routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK.update(orig_streak)

    def test_heater_does_not_enable_when_already_at_or_above_derived_target(self):
        """
        If heating tank is already >= min(38.0, main_sp + 6.0) (e.g. >= 32.0C for 26.0C main setpoint),
        heater must NOT turn on during adjusting phase and adjusting clears.
        """
        piUtils._active_thermal_system = "heating"
        piUtils._heating_tank_adjusting = True
        piUtils.heatingValvePosition = 0
        piUtils.heatingValveOpen = False

        for temp_val in (32.0, 33.0, 35.0):
            piUtils.applyHeatingTankControl(heating_tank_temp=temp_val, main_temp_setpoint=26.0)
            self.assertFalse(piUtils.heaterActive)
        self.assertFalse(piUtils._heating_tank_adjusting)

    def test_maintenance_mode_preserves_heating_tank_adjusting_state(self):
        """Entering and exiting regular maintenance mode preserves _heating_tank_adjusting."""
        piUtils._active_thermal_system = "heating"
        piUtils._heating_tank_adjusting = True
        piUtils.heatingValvePosition = 0
        piUtils.heatingValveOpen = False

        piUtils.enter_maintenance_mode()
        piUtils.exit_maintenance_mode()
        self.assertTrue(piUtils._heating_tank_adjusting)

        # Heats below 32.0C (for 26.0C main setpoint) and turns OFF immediately at 32.0C
        for _ in range(3):
            piUtils.applyHeatingTankControl(heating_tank_temp=30.0, main_temp_setpoint=26.0)
        self.assertTrue(piUtils.heaterActive)

        piUtils.applyHeatingTankControl(heating_tank_temp=32.0, main_temp_setpoint=26.0)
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
    # 3. START ADJUSTING: HEATING TANK SKIPS ADJUSTING WHEN NOT NEEDED OR ALREADY WARM
    # -------------------------------------------------------------------------
    def test_startup_skips_heating_tank_adjusting_when_already_warm_or_cooling_needed(self):
        """
        If at initial startup either:
        - Heating is not required (main & room already at setpoint or cooling needed), OR
        - Heating tank is already >= min(38.0, main_sp + 6.0):
        heating tank adjusting is skipped immediately and main tank control runs on tick 1.
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        try:
            # Case A: Main tank & room already at setpoint -> skips heating tank adjust & enters RUNNING
            piUtils.begin_initial_startup(self.app)
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                room_temp=26.0,
                heating_tank_temp=35.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {"temperature": 26.0, "room_temperature": 26.0, "heating_tank_temperature": 35.0, "dissolved_oxygen": 7.2},
                targets={"temperature_setpoint": 26.0, "dissolved_oxygen_setpoint": 7.2},
            )
            self.assertFalse(piUtils.heaterActive)
            self.assertFalse(piUtils._heating_tank_adjusting)
            self.assertTrue(piUtils._startup_heating_tank_ready)
            self.assertTrue(piUtils._startup_main_temp_ready)
            self.assertTrue(piUtils._startup_do_ready)
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_RUNNING)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])

            # Case B: Main tank needs cooling (30C vs 26C, room 29C) with heating tank >= setpoint (26.5C)
            # -> begins cooling on tick 1 without waiting for heater
            piUtils.cancel_pump_timers()
            piUtils.begin_initial_startup(self.app)
            for _ in range(3):
                piUtils.run_automated_control_cycle(
                    temperature=30.0,
                    temp_setpoint=26.0,
                    room_temp=29.0,
                    heating_tank_temp=26.5,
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

    def test_exiting_startup_maintenance_sets_adjusting_only_when_heating_needed_and_cold(self):
        """
        When exiting initial startup maintenance mode:
        - If heating is not needed (room/main >= setpoint) or heating tank >= min(38, main_sp+6),
          SETPOINT_ADJUSTING['heating_tank_temperature'] starts as False.
        - If heating IS needed (cold room) and heating tank < min(38, main_sp+6),
          SETPOINT_ADJUSTING['heating_tank_temperature'] starts as True.
        """
        orig_times = dict(routes.SETPOINT_UPDATED_AT)
        orig_start = dict(routes.IS_SYSTEM_START)
        orig_adj = dict(routes.SETPOINT_ADJUSTING)
        try:
            sliders = {"temperature_setpoint": 26.0, "dissolved_oxygen_setpoint": 7.2, "led_intensity": 1000.0}

            # Case 1: Cooling needed (main 29C, room 30C) with heating tank >= setpoint (26.5C) -> NOT adjusting
            piUtils.cleanupGpio()
            piUtils.initialize_system_for_startup(self.app)
            latest_cool = {"temperature": 29.0, "room_temperature": 30.0, "heating_tank_temperature": 26.5, "dissolved_oxygen": 7.2}
            with patch.object(routes, "get_control_settings", return_value=sliders), \
                 patch.object(routes, "get_latest_reading", return_value=latest_cool):
                res = self.client.post("/api/maintenance/mode", json={"active": False})
                self.assertEqual(res.status_code, 200)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])
            piUtils.cancel_pump_timers()

            # Case 1b: Cooling needed (main 29C, room 30C) with heating tank < setpoint (25.0C) -> Adjusting up to setpoint
            piUtils.cleanupGpio()
            piUtils.initialize_system_for_startup(self.app)
            latest_cool_cold_ht = {"temperature": 29.0, "room_temperature": 30.0, "heating_tank_temperature": 25.0, "dissolved_oxygen": 7.2}
            with patch.object(routes, "get_control_settings", return_value=sliders), \
                 patch.object(routes, "get_latest_reading", return_value=latest_cool_cold_ht):
                res = self.client.post("/api/maintenance/mode", json={"active": False})
                self.assertEqual(res.status_code, 200)
            self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            piUtils.cancel_pump_timers()

            # Case 2: Heating needed (room 22C) and heating tank already >= 32.0C -> NOT adjusting
            piUtils.cleanupGpio()
            piUtils.initialize_system_for_startup(self.app)
            latest_warm = {"temperature": 22.0, "room_temperature": 22.0, "heating_tank_temperature": 32.5, "dissolved_oxygen": 7.2}
            with patch.object(routes, "get_control_settings", return_value=sliders), \
                 patch.object(routes, "get_latest_reading", return_value=latest_warm):
                res = self.client.post("/api/maintenance/mode", json={"active": False})
                self.assertEqual(res.status_code, 200)
            self.assertFalse(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            piUtils.cancel_pump_timers()

            # Case 3: Heating needed (room 22C) and heating tank cold (25C < 32C) -> Adjusting!
            piUtils.cleanupGpio()
            piUtils.initialize_system_for_startup(self.app)
            latest_cold = {"temperature": 22.0, "room_temperature": 22.0, "heating_tank_temperature": 25.0, "dissolved_oxygen": 7.2}
            with patch.object(routes, "get_control_settings", return_value=sliders), \
                 patch.object(routes, "get_latest_reading", return_value=latest_cold):
                res = self.client.post("/api/maintenance/mode", json={"active": False})
                self.assertEqual(res.status_code, 200)
            self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
            piUtils.cancel_pump_timers()
        finally:
            piUtils.cancel_pump_timers()
            routes.SETPOINT_UPDATED_AT.update(orig_times)
            routes.IS_SYSTEM_START.update(orig_start)
            routes.SETPOINT_ADJUSTING.update(orig_adj)

    def test_dashboard_js_heating_tank_gauge_uses_derived_target_and_overtemp_thresholds(self):
        """
        In dashboard.js, without a heating_tank_setpoint slider:
        - Startup adjusting uses derived target min(38, temperature_setpoint + 6).
        - Readings >= target clear startup adjusting and report Optimal (<= 41C), Warning (> 41C), or Critical (> 42C).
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
    temperature: 22.0,
    heating_tank_temperature: htTemp,
    dissolved_oxygen: 7.2,
    salinity: 15.0,
    ph: 7.5,
  });
  return elementsById["heating_tank_temperature-status"].textContent;
}

const t0 = Date.now();
socketHandlers.controls_updated({
  sliders: { temperature_setpoint: 26 },
  setpoint_times: { temperature: t0, heating_tank_temperature: t0, dissolved_oxygen: t0 },
  is_system_start: { temperature: true, heating_tank_temperature: true, dissolved_oxygen: true },
  adjusting_state: { temperature: true, heating_tank_temperature: true, dissolved_oxygen: false },
});

// Derived target for 26C is 32C; at 28C it is Adjusting
const statusAt28 = emitReading(28.0);
assert.strictEqual(statusAt28, "Adjusting", `Expected Adjusting at 28.0C, got ${statusAt28}`);

// 3 consecutive readings >= 32C derived target -> clears startup adjusting and shows Optimal
emitReading(34.0);
emitReading(34.0);
const statusAt34 = emitReading(34.0);
assert.strictEqual(statusAt34, "Optimal", `Expected Optimal at 34.0C, got ${statusAt34}`);

// At 40.5C (<= 41C) -> Optimal; at 41.5C (> 41C) -> Warning; at 42.5C (> 42C) -> Critical
const statusAt40_5 = emitReading(40.5);
assert.strictEqual(statusAt40_5, "Optimal", `Expected Optimal at 40.5C, got ${statusAt40_5}`);
const statusAt41_5 = emitReading(41.5);
assert.strictEqual(statusAt41_5, "Warning", `Expected Warning at 41.5C, got ${statusAt41_5}`);
const statusAt42_5 = emitReading(42.5);
assert.strictEqual(statusAt42_5, "Critical", `Expected Critical at 42.5C, got ${statusAt42_5}`);

console.log(JSON.stringify({ statusAt28, statusAt34, statusAt40_5, statusAt41_5, statusAt42_5 }));
"""
        proc = subprocess.run(
            ["node", "-e", js_script, str(ROOT / "app" / "static" / "js" / "dashboard.js")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")
        res = json.loads(proc.stdout)
        self.assertEqual(res["statusAt28"], "Adjusting")
        self.assertEqual(res["statusAt34"], "Optimal")
        self.assertEqual(res["statusAt40_5"], "Optimal")
        self.assertEqual(res["statusAt41_5"], "Warning")
        self.assertEqual(res["statusAt42_5"], "Critical")


if __name__ == "__main__":
    unittest.main()
