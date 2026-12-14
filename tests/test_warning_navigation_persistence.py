import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.config import Config
import app.api.piUtils as piUtils
import app.api.routes as routes


ROOT = Path(__file__).resolve().parent.parent


class TestWarningPersistenceAcrossNavigation(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        db_path = Path(self._tmpdir.name) / "test.db"

        class TestConfig(Config):
            TESTING = True
            DATABASE = str(db_path)

        self.app = create_app(TestConfig)
        self.app_context = self.app.app_context()
        self.app_context.push()
        self.client = self.app.test_client()

        self._orig_times = dict(routes.SETPOINT_UPDATED_AT)
        self._orig_start = dict(routes.IS_SYSTEM_START)
        self._orig_adj = dict(routes.SETPOINT_ADJUSTING)

        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()

    def tearDown(self):
        piUtils.cancel_pump_timers()
        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()
        routes.SETPOINT_UPDATED_AT.update(self._orig_times)
        routes.IS_SYSTEM_START.update(self._orig_start)
        routes.SETPOINT_ADJUSTING.update(self._orig_adj)
        self.app_context.pop()
        self._tmpdir.cleanup()

    def test_backend_temp_and_do_do_not_revert_to_adjusting_during_heating_tank_startup(self):
        """
        During STARTUP_PHASE_HEATING_TANK_ADJUST (heating tank still warming up):
        - If main tank temperature enters optimal (< 1.0C from setpoint) and then drifts
          to Warning (>= 1.0C), SETPOINT_ADJUSTING['temperature'] must stay False.
        - If dissolved oxygen enters optimal (< 0.5 mg/L, even if > 0.3 mg/L DO_TOLERANCE)
          and then drifts to Warning (>= 0.5 mg/L), SETPOINT_ADJUSTING['dissolved_oxygen']
          must stay False.
        """
        piUtils.begin_initial_startup(self.app)
        self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
        self.assertTrue(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

        targets = {
            "temperature_setpoint": 26.0,
            "dissolved_oxygen_setpoint": 7.2,
        }

        # Step 1: Room is colder (22.0C) so heating system IS required, heating tank is still cold (28.0C < 32.0C),
        # while main tank temp is within 1.0C optimal gauge band (25.6C, < 26.0C setpoint so heating still needed)
        # and DO is optimal on the gauge (6.8 mg/L, diff=0.4 < 0.5, yet > 0.3 DO_TOLERANCE)
        # for 3 consecutive readings to clear adjusting.
        for _ in range(routes.ADJUSTING_CLEAR_CONSECUTIVE_REQUIRED):
            piUtils.run_automated_control_cycle(
                temperature=25.6,
                temp_setpoint=26.0,
                room_temp=22.0,
                heating_tank_temp=28.0,
                do_level=6.8,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {
                    "temperature": 25.6,
                    "room_temperature": 22.0,
                    "heating_tank_temperature": 28.0,
                    "dissolved_oxygen": 6.8,
                },
                targets=targets,
            )

        # Hardware startup flags still gate valves/startup completion,
        # while UI adjusting flags clear for metrics already in their optimal bands.
        self.assertFalse(piUtils._startup_heating_tank_ready)
        self.assertFalse(piUtils._startup_main_temp_ready)
        self.assertFalse(piUtils._startup_do_ready)
        self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

        # Step 2: Both temperature (24.5C, diff=1.5 >= 1.0) and DO (6.5 mg/L, diff=0.7 >= 0.5)
        # drift into Warning while heating tank is STILL warming up.
        piUtils.run_automated_control_cycle(
            temperature=24.5,
            temp_setpoint=26.0,
            room_temp=22.0,
            heating_tank_temp=29.0,
            do_level=6.5,
            do_setpoint=7.2,
        )
        routes.update_adjusting_state_for_reading(
            {
                "temperature": 24.5,
                "room_temperature": 22.0,
                "heating_tank_temperature": 29.0,
                "dissolved_oxygen": 6.5,
            },
            targets=targets,
        )

        # Neither temperature nor DO may flip back to Adjusting!
        self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

        # GET /api/controls must report adjusting_state=False for both temperature and DO
        resp = self.client.get("/api/controls")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertFalse(data["adjusting_state"]["temperature"])
        self.assertFalse(data["adjusting_state"]["dissolved_oxygen"])

    def test_backend_temp_and_do_do_not_revert_to_adjusting_during_main_adjust_phase(self):
        """
        During STARTUP_PHASE_MAIN_ADJUST (after heating tank is ready):
        - Cooling-focused temp entering < 1.0C (e.g. 26.7C or 26.3C while cooling extends to 26.0C)
          then drifting to Warning (27.2C) must keep SETPOINT_ADJUSTING['temperature'] = False.
        - DO entering 0.3 < diff < 0.5 (6.8 mg/L) then drifting to Warning (6.6 mg/L)
          must keep SETPOINT_ADJUSTING['dissolved_oxygen'] = False.
        """
        piUtils.begin_initial_startup(self.app)
        piUtils._startup_heating_tank_ready = True
        piUtils.startupPhase = piUtils.STARTUP_PHASE_MAIN_ADJUST

        targets = {
            "temperature_setpoint": 26.0,
            "heating_tank_setpoint": 40.0,
            "dissolved_oxygen_setpoint": 7.2,
        }

        # Temp reaches 26.7C (< 1.0C optimal band, but >= 0.5C TEMP_TOLERANCE),
        # DO reaches 6.8 mg/L (< 0.5 optimal band, but > 0.3 DO_TOLERANCE) for 3 consecutive readings.
        for _ in range(routes.ADJUSTING_CLEAR_CONSECUTIVE_REQUIRED):
            piUtils.run_automated_control_cycle(
                temperature=26.7,
                temp_setpoint=26.0,
                secondary_temp=26.7,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=6.8,
                do_setpoint=7.2,
            )
            routes.update_adjusting_state_for_reading(
                {
                    "temperature": 26.7,
                    "heating_tank_temperature": 40.0,
                    "dissolved_oxygen": 6.8,
                },
                targets=targets,
            )
        self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

        # Both drift into Warning
        routes.update_adjusting_state_for_reading(
            {
                "temperature": 27.2,
                "heating_tank_temperature": 40.0,
                "dissolved_oxygen": 6.6,
            },
            targets=targets,
        )
        self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

    def test_backend_exiting_startup_maintenance_evaluates_existing_optimal_readings(self):
        """
        When exiting initial startup maintenance mode, parameters already within their
        optimal band immediately have adjusting_state=False while out-of-range parameters
        start with adjusting_state=True.
        """
        piUtils.initialize_system_for_startup(self.app)
        self.assertTrue(piUtils.is_startup_maintenance_pending())

        sliders = {
            "temperature_setpoint": 26.0,
            "dissolved_oxygen_setpoint": 7.2,
            "led_intensity": 1000.0,
        }
        latest = {
            "temperature": 25.6,             # optimal (< 1.0C) but below setpoint 26.0C
            "room_temperature": 22.0,        # room colder -> heating system required
            "heating_tank_temperature": 28.0,  # below derived target 32.0C -> adjusting
            "dissolved_oxygen": 7.0,          # optimal (< 0.5 mg/L)
        }

        with patch.object(routes, "get_control_settings", return_value=sliders), \
             patch.object(routes, "get_latest_reading", return_value=latest):
            res = self.client.post("/api/maintenance/mode", json={"active": False})
            self.assertEqual(res.status_code, 200)

        self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

    def test_frontend_home_to_view_graph_and_back_preserves_warning_for_temp_and_do(self):
        """
        End-to-end Node.js test simulating full page navigation:
          Home (/) -> View Graph (/graph) -> Home (/)
        Verifies for BOTH temperature and dissolved oxygen (with non-default setpoints):
        1. When gauges show Warning on Home, navigating to View Graph and back to Home
           continues showing Warning (and yellow color), never reverting to Adjusting.
        2. Even if a stale server response with the same setpoint_times reports
           adjusting_state=true, the client never regresses an already-reached setpoint
           from Warning back to Adjusting.
        3. When a genuine setpoint change occurs (new setpoint_times + new target),
           the gauge enters Adjusting and preserves Adjusting across View Graph -> Home.
        """
        node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const code = fs.readFileSync(process.argv[1], "utf8");

const sharedSessionStorage = new Map();
const sharedLocalStorage = new Map();

function createStorage(map) {
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
  };
}

function makeElement(id, attrs = {}) {
  const classes = new Set();
  const styles = {};
  const listeners = {};
  return {
    id,
    dataset: { ...attrs },
    textContent: "",
    innerHTML: "",
    value: attrs.value !== undefined ? String(attrs.value) : "",
    min: attrs.min !== undefined ? String(attrs.min) : "",
    max: attrs.max !== undefined ? String(attrs.max) : "",
    hidden: false,
    title: "",
    lastChild: { textContent: "" },
    style: {
      setProperty: (k, v) => { styles[k] = v; },
      getPropertyValue: (k) => styles[k] || "",
    },
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (classes.has(c)) classes.delete(c); else classes.add(c);
        } else if (force) {
          classes.add(c);
        } else {
          classes.delete(c);
        }
      },
      contains: (c) => classes.has(c),
    },
    setAttribute: () => {},
    getAttribute: () => null,
    removeAttribute: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: (ev, fn) => { listeners[ev] = fn; },
    trigger: (ev) => { if (listeners[ev]) listeners[ev](); },
    _styles: styles,
  };
}

function mountPage(pageType, serverState) {
  const isHome = pageType === "home";
  const ids = {};
  const gauges = {};
  const sliders = [];

  if (isHome) {
    ["temperature", "heating_tank_temperature", "dissolved_oxygen", "salinity", "ph"].forEach((m) => {
      ids[`${m}-value`] = makeElement(`${m}-value`);
      ids[`${m}-status`] = makeElement(`${m}-status`);
      ids[`${m}-setpoint-value`] = makeElement(`${m}-setpoint-value`);
      gauges[m] = makeElement(`gauge-${m}`, { gauge: m });
    });
    // Hardcoded HTML defaults from home.html (deliberately different from server setpoints 28C and 6.0 mg/L)
    sliders.push(makeElement("slider-temp", { controlSlider: "temperature_setpoint", value: "26", min: "15", max: "35" }));
    sliders.push(makeElement("slider-ht", { controlSlider: "heating_tank_setpoint", value: "40", min: "27", max: "40" }));
    sliders.push(makeElement("slider-do", { controlSlider: "dissolved_oxygen_setpoint", value: "7.2", min: "0", max: "10" }));
  }
  ids["status-indicator-nav"] = makeElement("status-indicator-nav");
  ids["alert-modal-overlay"] = makeElement("alert-modal-overlay");
  ids["alert-docked-card"] = makeElement("alert-docked-card");
  ids["alert-modal-body"] = makeElement("alert-modal-body");

  let domReady = null;
  const socketHandlers = {};
  const mockSocket = {
    connected: true,
    on: (ev, fn) => { socketHandlers[ev] = fn; },
    emit: () => {},
  };

  const doc = {
    getElementById: (id) => ids[id] || null,
    querySelector: (sel) => {
      if (sel === '[data-page="graph"]') return isHome ? null : {};
      const gMatch = sel.match(/\[data-gauge="([^"]+)"\]/);
      if (gMatch) return gauges[gMatch[1]] || null;
      const sMatch = sel.match(/\[data-control-slider="([^"]+)"\]/);
      if (sMatch) return sliders.find((s) => s.dataset.controlSlider === sMatch[1]) || null;
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === "[data-control-slider]") return sliders;
      return [];
    },
    addEventListener: (ev, fn) => {
      if (ev === "DOMContentLoaded") domReady = fn;
    },
    activeElement: null,
  };

  const win = {
    HATCHERY_METRICS: {
      temperature: { label: "Temperature", shortLabel: "Temperature", unit: "°C", min: 15, max: 35, decimals: 1 },
      dissolved_oxygen: { label: "Dissolved Oxygen", shortLabel: "Dissolved Oxygen", unit: "mg/L", min: 0, max: 10, decimals: 1 },
      salinity: { label: "Salinity", shortLabel: "Salinity", unit: "ppt", min: 0, max: 35, decimals: 1 },
      ph: { label: "pH Level", shortLabel: "pH", unit: "", min: 0, max: 14, decimals: 1 },
    },
    HatcherySound: { updateAlarmState: () => {}, stopAllAudio: () => {} },
    dispatchEvent: () => {},
    addEventListener: () => {},
    sessionStorage: createStorage(sharedSessionStorage),
    localStorage: createStorage(sharedLocalStorage),
  };

  const fetchMock = async (url) => {
    if (url === "/api/controls") {
      return {
        ok: true,
        json: async () => ({
          sliders: { ...serverState.sliders },
          valves: {},
          setpoint_times: { ...serverState.setpoint_times },
          is_system_start: { ...serverState.is_system_start },
          adjusting_state: { ...serverState.adjusting_state },
        }),
      };
    }
    if (url === "/api/thresholds") {
      return {
        ok: true,
        json: async () => ({
          thresholds: [
            { metric: "temperature", min_value: serverState.sliders.temperature_setpoint, max_value: serverState.sliders.temperature_setpoint },
            { metric: "heating_tank_temperature", min_value: serverState.sliders.heating_tank_setpoint, max_value: serverState.sliders.heating_tank_setpoint },
            { metric: "dissolved_oxygen", min_value: serverState.sliders.dissolved_oxygen_setpoint, max_value: serverState.sliders.dissolved_oxygen_setpoint },
            { metric: "ph", min_value: 7.4, max_value: 8.4 },
            { metric: "salinity", min_value: 28.0, max_value: 35.0 },
          ],
        }),
      };
    }
    if (url === "/api/readings/latest") {
      return {
        ok: true,
        json: async () => ({
          reading: { ...serverState.latestReading },
        }),
      };
    }
    return { ok: true, json: async () => ({ notifications: [], unread_count: 0, readings: [] }) };
  };

  const ctx = vm.createContext({
    window: win,
    document: doc,
    sessionStorage: win.sessionStorage,
    localStorage: win.localStorage,
    io: () => mockSocket,
    fetch: fetchMock,
    CustomEvent: function(name, opts) { this.name = name; this.detail = opts && opts.detail; },
    console,
    Date,
    Math,
    Number,
    Array,
    Map,
    Set,
    JSON,
    Promise,
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
  });

  vm.runInContext(code, ctx);
  assert.ok(domReady, "DOMContentLoaded handler must exist");

  return {
    ids,
    gauges,
    socketHandlers,
    rate: ctx.window.HatcheryRateOfChange,
    init: async () => {
      await domReady();
      if (socketHandlers.controls_updated) {
        socketHandlers.controls_updated({
          sliders: { ...serverState.sliders },
          setpoint_times: { ...serverState.setpoint_times },
          is_system_start: { ...serverState.is_system_start },
          adjusting_state: { ...serverState.adjusting_state },
        });
      }
      if (socketHandlers.connect) {
        await socketHandlers.connect();
      }
    },
  };
}

(async () => {
  const serverState = {
    sliders: {
      temperature_setpoint: 28.0,
      heating_tank_setpoint: 40.0,
      dissolved_oxygen_setpoint: 6.0,
    },
    setpoint_times: {
      temperature: 1700000000000,
      heating_tank_temperature: 1700000000000,
      dissolved_oxygen: 1700000000000,
    },
    is_system_start: {
      temperature: false,
      heating_tank_temperature: false,
      dissolved_oxygen: false,
    },
    adjusting_state: {
      temperature: true,
      heating_tank_temperature: true,
      dissolved_oxygen: true,
    },
    latestReading: {
      temperature: 28.2,         // optimal (< 1.0C of 28)
      heating_tank_temperature: 35.0,
      dissolved_oxygen: 5.7,     // optimal (< 0.5 mg/L of 6.0)
      ph: 7.8,
      salinity: 31.0,
      timestamp: new Date().toISOString(),
    },
  };

  // 1. Home page boots while readings are optimal -> adjusting clears for temp and DO
  const home1 = mountPage("home", serverState);
  await home1.init();
  assert.strictEqual(home1.ids["temperature-status"].textContent, "Optimal");
  assert.strictEqual(home1.ids["dissolved_oxygen-status"].textContent, "Optimal");

  // 2. Both temperature (29.2C, diff=1.2 -> Warning) and DO (5.4 mg/L, diff=0.6 -> Warning) drift to Warning
  serverState.adjusting_state.temperature = false;
  serverState.adjusting_state.dissolved_oxygen = false;
  serverState.latestReading = {
    ...serverState.latestReading,
    temperature: 29.2,
    dissolved_oxygen: 5.4,
  };
  home1.socketHandlers.sensor_update(serverState.latestReading);
  assert.strictEqual(home1.ids["temperature-status"].textContent, "Warning");
  assert.strictEqual(home1.ids["dissolved_oxygen-status"].textContent, "Warning");

  // 3. User navigates to View Graph (/graph)
  const graph1 = mountPage("graph", serverState);
  await graph1.init();
  assert.strictEqual(graph1.rate.isRateOfChangeAdjusting("temperature", 29.2), false);
  assert.strictEqual(graph1.rate.isRateOfChangeAdjusting("dissolved_oxygen", 5.4), false);

  // 4. User navigates back to Home (/) -> BOTH gauges must still show Warning (yellow), NOT Adjusting
  const home2 = mountPage("home", serverState);
  await home2.init();
  assert.strictEqual(home2.ids["temperature-status"].textContent, "Warning", "Temp must stay Warning after View Graph -> Home");
  assert.strictEqual(home2.gauges.temperature._styles["--gauge-color"], "#fbbf24");
  assert.strictEqual(home2.ids["dissolved_oxygen-status"].textContent, "Warning", "DO must stay Warning after View Graph -> Home");
  assert.strictEqual(home2.gauges.dissolved_oxygen._styles["--gauge-color"], "#fbbf24");

  // 5. Defense-in-depth: even if server erroneously sends stale adjusting_state=true for the SAME setpoint_times,
  //    neither temperature nor DO regresses from Warning back to Adjusting on View Graph -> Home!
  serverState.adjusting_state.temperature = true;
  serverState.adjusting_state.dissolved_oxygen = true;
  const graph2 = mountPage("graph", serverState);
  await graph2.init();
  const home3 = mountPage("home", serverState);
  await home3.init();
  assert.strictEqual(home3.ids["temperature-status"].textContent, "Warning", "Temp must not regress to Adjusting for same setpoint");
  assert.strictEqual(home3.ids["dissolved_oxygen-status"].textContent, "Warning", "DO must not regress to Adjusting for same setpoint");

  // 6. Genuine setpoint change (new setpoint_times + new targets) DOES enter Adjusting
  //    and stays Adjusting across View Graph -> Home while still outside optimal band.
  serverState.sliders.temperature_setpoint = 31.0;
  serverState.sliders.dissolved_oxygen_setpoint = 7.5;
  serverState.setpoint_times.temperature = 1700000050000;
  serverState.setpoint_times.dissolved_oxygen = 1700000050000;
  serverState.adjusting_state.temperature = true;
  serverState.adjusting_state.dissolved_oxygen = true;

  home3.socketHandlers.controls_updated({
    sliders: { ...serverState.sliders },
    setpoint_times: { ...serverState.setpoint_times },
    is_system_start: { ...serverState.is_system_start },
    adjusting_state: { ...serverState.adjusting_state },
  });
  assert.strictEqual(home3.ids["temperature-status"].textContent, "Adjusting", "Temp must enter Adjusting on new setpoint");
  assert.strictEqual(home3.ids["dissolved_oxygen-status"].textContent, "Adjusting", "DO must enter Adjusting on new setpoint");

  const graph3 = mountPage("graph", serverState);
  await graph3.init();
  const home4 = mountPage("home", serverState);
  await home4.init();
  assert.strictEqual(home4.ids["temperature-status"].textContent, "Adjusting", "Temp must remain Adjusting across View Graph -> Home for new setpoint");
  assert.strictEqual(home4.ids["dissolved_oxygen-status"].textContent, "Adjusting", "DO must remain Adjusting across View Graph -> Home for new setpoint");

  console.log("WARNING_NAV_PERSISTENCE_PASSED");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        dashboard_js = str(ROOT / "app" / "static" / "js" / "dashboard.js")
        proc = subprocess.run(
            ["node", "-e", node_script, dashboard_js],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\nSTDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
        self.assertIn("WARNING_NAV_PERSISTENCE_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
