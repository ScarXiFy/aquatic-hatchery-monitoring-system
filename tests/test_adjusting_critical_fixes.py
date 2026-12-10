import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import create_app
from app.config import Config
import app.api.piUtils as piUtils
import app.api.routes as routes


class TestAdjustingCriticalFixes(unittest.TestCase):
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
        self._orig_streak = dict(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK)

        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()

    def tearDown(self):
        piUtils.cancel_pump_timers()
        piUtils.cleanupGpio()
        piUtils.reset_temperature_control_state()
        routes.SETPOINT_UPDATED_AT.update(self._orig_times)
        routes.IS_SYSTEM_START.update(self._orig_start)
        routes.SETPOINT_ADJUSTING.update(self._orig_adj)
        routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK.update(self._orig_streak)
        self.app_context.pop()
        self._tmpdir.cleanup()

    # ------------------------------------------------------------------
    # Fix 1: Stale startup readiness flags must not wipe SETPOINT_ADJUSTING
    #        after a user setpoint change while startup is still in progress
    # ------------------------------------------------------------------
    def test_fix1_startup_ready_flags_do_not_clobber_user_setpoint_adjusting(self):
        piUtils.begin_initial_startup(self.app)
        # Heating tank and main temp became ready during startup, while DO has NOT
        # finished yet (so startupPhase stays STARTUP_PHASE_MAIN_ADJUST).
        piUtils._startup_heating_tank_ready = True
        piUtils._startup_main_temp_ready = True
        piUtils._startup_do_ready = False
        piUtils.startupPhase = piUtils.STARTUP_PHASE_MAIN_ADJUST
        self.assertTrue(piUtils.is_startup_adjusting())

        # User changes main temp setpoint from 26 -> 30 while current reading is 26.0C (Critical diff=4C)
        # and heating tank setpoint from 40 -> 34 while current reading is 39.5C (Critical diff=5.5C)
        latest = {
            "temperature": 26.0,
            "heating_tank_temperature": 39.5,
            "dissolved_oxygen": 5.0,
        }
        with patch.object(routes, "get_latest_reading", return_value=latest):
            res = self.client.post(
                "/api/controls/sliders",
                json={
                    "temperature_setpoint": 30.0,
                    "heating_tank_setpoint": 34.0,
                    "dissolved_oxygen_setpoint": 7.2,
                    "led_intensity": 1000.0,
                },
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data["adjusting_state"]["temperature"])
            self.assertTrue(data["adjusting_state"]["heating_tank_temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["temperature"])
            self.assertFalse(routes.IS_SYSTEM_START["heating_tank_temperature"])

        # Subsequent sensor ticks while startup is STILL in progress must NOT clear
        # SETPOINT_ADJUSTING for user-changed setpoints!
        targets = {
            "temperature_setpoint": 30.0,
            "heating_tank_setpoint": 34.0,
            "dissolved_oxygen_setpoint": 7.2,
        }
        for _ in range(5):
            routes.update_adjusting_state_for_reading(latest, targets=targets)

        self.assertTrue(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["heating_tank_temperature"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

        # GET /api/controls still reports adjusting_state=True
        ctrl = self.client.get("/api/controls").get_json()
        self.assertTrue(ctrl["adjusting_state"]["temperature"])
        self.assertTrue(ctrl["adjusting_state"]["heating_tank_temperature"])

    # ------------------------------------------------------------------
    # Fix 3 (Backend): 3-reading debounce + no clearing during maintenance mode
    # ------------------------------------------------------------------
    def test_fix3_backend_single_spike_does_not_clear_adjusting_and_requires_3_consecutive(self):
        targets = {
            "temperature_setpoint": 30.0,
            "heating_tank_setpoint": 40.0,
            "dissolved_oxygen_setpoint": 7.2,
        }
        routes.SETPOINT_ADJUSTING["temperature"] = True
        routes.SETPOINT_ADJUSTING["dissolved_oxygen"] = True
        routes.IS_SYSTEM_START["temperature"] = False
        routes.IS_SYSTEM_START["dissolved_oxygen"] = False
        routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["temperature"] = 0
        routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["dissolved_oxygen"] = 0

        # 2 readings dip inside optimal band, then glitch back to Critical range
        routes.update_adjusting_state_for_reading({"temperature": 29.3, "dissolved_oxygen": 7.0}, targets=targets)
        self.assertTrue(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

        routes.update_adjusting_state_for_reading({"temperature": 29.4, "dissolved_oxygen": 7.1}, targets=targets)
        self.assertTrue(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

        # Reading spikes back to Critical range -> resets streak, stays Adjusting!
        routes.update_adjusting_state_for_reading({"temperature": 26.5, "dissolved_oxygen": 5.5}, targets=targets)
        self.assertTrue(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])
        self.assertEqual(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["temperature"], 0)
        self.assertEqual(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["dissolved_oxygen"], 0)

        # Now 3 consecutive readings genuinely inside optimal band clear Adjusting
        for i in range(3):
            routes.update_adjusting_state_for_reading({"temperature": 29.5, "dissolved_oxygen": 7.0}, targets=targets)
            if i < 2:
                self.assertTrue(routes.SETPOINT_ADJUSTING["temperature"])
                self.assertTrue(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertFalse(routes.SETPOINT_ADJUSTING["dissolved_oxygen"])

    def test_fix3_backend_maintenance_mode_does_not_clear_adjusting(self):
        targets = {
            "temperature_setpoint": 30.0,
            "heating_tank_setpoint": 40.0,
            "dissolved_oxygen_setpoint": 7.2,
        }
        routes.SETPOINT_ADJUSTING["temperature"] = True
        routes.IS_SYSTEM_START["temperature"] = False
        routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["temperature"] = 0

        piUtils.enter_maintenance_mode()
        self.assertTrue(piUtils.is_maintenance_mode())

        for _ in range(5):
            routes.update_adjusting_state_for_reading({"temperature": 29.9}, targets=targets)

        self.assertTrue(routes.SETPOINT_ADJUSTING["temperature"])
        self.assertEqual(routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["temperature"], 0)

    def test_fix3_simulator_calls_update_adjusting_only_outside_maintenance(self):
        sim_src = (ROOT / "app" / "sensors" / "simulator.py").read_text()
        self.assertEqual(sim_src.count("update_adjusting_state_for_reading("), 1)
        maint_idx = sim_src.index("if not is_maintenance_mode():")
        adj_idx = sim_src.index("update_adjusting_state_for_reading(")
        self.assertGreater(adj_idx, maint_idx)

    # ------------------------------------------------------------------
    # Fix 2: charts.js (View Graph) must NOT mutate setpointTrackers with
    #        downsampled Day points or Week daily averages
    # ------------------------------------------------------------------
    def test_fix2_charts_js_read_only_adjusting_and_day_preserves_latest_point(self):
        dashboard_js = str(ROOT / "app" / "static" / "js" / "dashboard.js")
        charts_js = str(ROOT / "app" / "static" / "js" / "charts.js")

        node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const dashCode = fs.readFileSync(process.argv[1], "utf8");
const chartsCode = fs.readFileSync(process.argv[2], "utf8");

const storage = new Map();
const makeStorage = () => ({
  getItem: (k) => (storage.has(k) ? storage.get(k) : null),
  setItem: (k, v) => storage.set(k, String(v)),
  removeItem: (k) => storage.delete(k),
});

function makeEl(id, attrs = {}) {
  return {
    id,
    dataset: { ...attrs },
    textContent: "",
    innerHTML: "",
    className: "",
    hidden: false,
    classList: { add: () => {}, remove: () => {}, toggle: () => {} },
    style: { setProperty: () => {} },
    addEventListener: () => {},
    setAttribute: () => {},
    getAttribute: () => null,
    querySelector: () => makeEl("child"),
    querySelectorAll: () => [],
  };
}

const badgeTemp = makeEl("badge-temp", { chartStatus: "temperature" });
const kpiTemp = makeEl("kpi-temp", { kpiStatus: "temperature" });
const statCurrentTemp = makeEl("stat-current-temp");
const statsContainerTemp = {
  querySelector: (sel) => (sel === '[data-stat="current"]' ? statCurrentTemp : makeEl("stat")),
};
const rangeButtons = [
  makeEl("btn-day", { historyRange: "day" }),
  makeEl("btn-week", { historyRange: "week" }),
];
const rangeListeners = {};
rangeButtons.forEach((btn) => {
  btn.addEventListener = (ev, fn) => { rangeListeners[btn.dataset.historyRange] = fn; };
});

const tempCanvas = makeEl("temperature-chart", { chart: "history", metric: "temperature" });
const windowListeners = {};
const domListeners = [];
const socketHandlers = {};

// Build 150 readings in the last 2 hours:
// First 148 readings at 26.0C (within optimal of 26.0C setpoint),
// Last 2 readings at 30.0C (Critical diff=4C from 26.0C setpoint, currently Adjusting!)
const now = Date.now();
const historyReadings = [];
for (let i = 0; i < 150; i++) {
  historyReadings.push({
    id: i + 1,
    timestamp: new Date(now - (150 - i) * 3000).toISOString(),
    temperature: i < 148 ? 26.0 : 30.0,
    dissolved_oxygen: 7.2,
    ph: 7.8,
    salinity: 30.0,
  });
}

const serverControls = {
  sliders: { temperature_setpoint: 26, heating_tank_setpoint: 40, dissolved_oxygen_setpoint: 7.2, led_intensity: 1000 },
  valves: {},
  setpoint_times: { temperature: now - 5000, heating_tank_temperature: now - 5000, dissolved_oxygen: now - 5000 },
  is_system_start: { temperature: false, heating_tank_temperature: false, dissolved_oxygen: false },
  adjusting_state: { temperature: true, heating_tank_temperature: false, dissolved_oxygen: false },
};

const fetchMock = async (url) => {
  if (url === "/api/controls") return { ok: true, json: async () => serverControls };
  if (url === "/api/thresholds") {
    return {
      ok: true,
      json: async () => ({
        thresholds: [
          { metric: "temperature", min_value: 26, max_value: 26 },
          { metric: "dissolved_oxygen", min_value: 7.2, max_value: 7.2 },
          { metric: "ph", min_value: 7.4, max_value: 8.4 },
          { metric: "salinity", min_value: 28, max_value: 35 },
        ],
      }),
    };
  }
  if (url === "/api/readings/latest") {
    return { ok: true, json: async () => ({ reading: historyReadings[historyReadings.length - 1] }) };
  }
  if (url.startsWith("/api/readings/history")) {
    return { ok: true, json: async () => ({ readings: historyReadings }) };
  }
  return { ok: true, json: async () => ({ notifications: [], unread_count: 0, readings: [] }) };
};

class FakeChart {
  constructor(canvas, cfg) {
    this.data = cfg.data;
    this.options = cfg.options;
  }
  update() {}
  resize() {}
  static register() {}
}

const win = {
  addEventListener: (ev, fn) => {
    if (!windowListeners[ev]) windowListeners[ev] = [];
    windowListeners[ev].push(fn);
  },
  dispatchEvent: (ev) => {
    (windowListeners[ev.type] || []).forEach((fn) => fn(ev));
  },
  HatcherySound: { updateAlarmState: () => {}, stopAllAudio: () => {} },
  sessionStorage: makeStorage(),
  localStorage: makeStorage(),
};

const doc = {
  getElementById: (id) => (id === "temperature-chart" ? tempCanvas : null),
  querySelector: (sel) => {
    if (sel === '[data-page="graph"]') return {};
    if (sel === '[data-chart-status="temperature"]') return badgeTemp;
    if (sel === '[data-kpi-status="temperature"]') return kpiTemp;
    if (sel === '[data-chart-stats="temperature"]') return statsContainerTemp;
    return null;
  },
  querySelectorAll: (sel) => {
    if (sel === "canvas[data-chart='history']") return [tempCanvas];
    if (sel === "[data-history-range]") return rangeButtons;
    return [];
  },
  addEventListener: (ev, fn) => {
    if (ev === "DOMContentLoaded") domListeners.push(fn);
  },
  activeElement: null,
};

const ctx = vm.createContext({
  window: win,
  document: doc,
  sessionStorage: win.sessionStorage,
  localStorage: win.localStorage,
  Chart: FakeChart,
  io: () => ({ connected: true, on: (ev, fn) => { socketHandlers[ev] = fn; } }),
  fetch: fetchMock,
  CustomEvent: function (type, opts) { this.type = type; this.detail = opts && opts.detail; },
  console,
  setTimeout: () => 0,
  clearTimeout: () => {},
  setInterval: () => 0,
  requestAnimationFrame: (fn) => fn(),
  cancelAnimationFrame: () => {},
});

vm.runInContext(chartsCode, ctx);
vm.runInContext(dashCode, ctx);

(async () => {
  for (const fn of domListeners) {
    await fn();
  }
  // Wait for async chart history fetches to settle
  await new Promise((r) => setTimeout(r, 30));

  // Day mode must include final 30.0C point even with 150 > 120 readings, and stay Adjusting
  assert.strictEqual(statCurrentTemp.textContent, "30.0 °C", "Day mode must preserve the latest reading");
  assert.strictEqual(badgeTemp.textContent, "Adjusting", "Day chart badge must stay Adjusting");
  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.active, true, "Tracker must remain active");

  // Switch to Week mode: today's average of 148x26.0 + 2x30.0 is ~26.05C (within < 1.0C of 26.0C!).
  // Previously charts.js called isRateOfChangeAdjusting(26.05) and wiped tracker.active -> false!
  rangeListeners.week();
  await new Promise((r) => setTimeout(r, 30));

  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.active, true,
    "Week view daily average (26.05C) must NEVER clear active Adjusting state");
  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.hasReachedSetpoint, false,
    "Week view daily average must NEVER mark hasReachedSetpoint=true");
  assert.strictEqual(badgeTemp.textContent, "Adjusting",
    "Week view badge must stay Adjusting");

  // Live sensor_update at 30.0C after viewing Week tab must STILL be Adjusting, NOT Critical
  socketHandlers.sensor_update({
    id: 151,
    timestamp: new Date(now + 3000).toISOString(),
    temperature: 30.0,
    dissolved_oxygen: 7.2,
    ph: 7.8,
    salinity: 30.0,
  });
  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.active, true,
    "Tracker must still be Adjusting on live reading after Week view");
  assert.strictEqual(badgeTemp.textContent, "Adjusting",
    "Badge must remain Adjusting, never Critical");

  console.log("FIX2_CHARTS_READ_ONLY_PASSED");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, dashboard_js, charts_js],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("FIX2_CHARTS_READ_ONLY_PASSED", proc.stdout)

    # ------------------------------------------------------------------
    # Fix 3 & 4 (Frontend):
    # - Single spike / duplicate same-reading evaluation does not clear Adjusting
    # - Maintenance mode blocks clearing Adjusting
    # - sensor_update arriving before loadControls() completes does not trigger
    #   Critical alert modal/sound/DB notification or corrupt tracker state
    # ------------------------------------------------------------------
    def test_fix3_and_fix4_frontend_debounce_maintenance_and_load_race(self):
        dashboard_js = str(ROOT / "app" / "static" / "js" / "dashboard.js")

        node_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const code = fs.readFileSync(process.argv[1], "utf8");

function makeEl(id, attrs = {}) {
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
    hidden: true,
    lastChild: { textContent: "" },
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      toggle: (c, f) => (f ? classes.add(c) : classes.delete(c)),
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

const ids = {
  "temperature-value": makeEl("temperature-value"),
  "temperature-status": makeEl("temperature-status"),
  "heating_tank_temperature-value": makeEl("heating_tank_temperature-value"),
  "heating_tank_temperature-status": makeEl("heating_tank_temperature-status"),
  "dissolved_oxygen-value": makeEl("dissolved_oxygen-value"),
  "dissolved_oxygen-status": makeEl("dissolved_oxygen-status"),
  "salinity-value": makeEl("salinity-value"),
  "salinity-status": makeEl("salinity-status"),
  "ph-value": makeEl("ph-value"),
  "ph-status": makeEl("ph-status"),
  "status-indicator-nav": makeEl("status-indicator-nav"),
  "alert-modal-overlay": makeEl("alert-modal-overlay"),
  "alert-docked-card": makeEl("alert-docked-card"),
  "alert-modal-body": makeEl("alert-modal-body"),
};
const gauges = {
  temperature: makeEl("g-temp", { gauge: "temperature" }),
  heating_tank_temperature: makeEl("g-ht", { gauge: "heating_tank_temperature" }),
  dissolved_oxygen: makeEl("g-do", { gauge: "dissolved_oxygen" }),
  salinity: makeEl("g-sal", { gauge: "salinity" }),
  ph: makeEl("g-ph", { gauge: "ph" }),
};

let resolveControlsFetch = null;
const fetchOrder = [];
const persistedNotifications = [];
let alarmTriggeredCount = 0;
let maintenanceActive = false;

const socketHandlers = {};
let domReady = null;

const fetchMock = (url, opts) => {
  fetchOrder.push(url);
  if (url === "/api/notifications" && opts && opts.method === "POST") {
    persistedNotifications.push(JSON.parse(opts.body));
    return Promise.resolve({ ok: true, json: async () => ({}) });
  }
  if (url === "/api/controls") {
    return new Promise((resolve) => {
      resolveControlsFetch = () =>
        resolve({
          ok: true,
          json: async () => ({
            sliders: {
              temperature_setpoint: 30,
              heating_tank_setpoint: 40,
              dissolved_oxygen_setpoint: 7.2,
              led_intensity: 1000,
            },
            valves: {},
            setpoint_times: { temperature: 500000, heating_tank_temperature: 500000, dissolved_oxygen: 500000 },
            is_system_start: { temperature: false, heating_tank_temperature: false, dissolved_oxygen: false },
            adjusting_state: { temperature: true, heating_tank_temperature: false, dissolved_oxygen: false },
          }),
        });
    });
  }
  if (url === "/api/thresholds") {
    return Promise.resolve({
      ok: true,
      json: async () => ({
        thresholds: [
          { metric: "temperature", min_value: 30, max_value: 30 },
          { metric: "heating_tank_temperature", min_value: 40, max_value: 40 },
          { metric: "dissolved_oxygen", min_value: 7.2, max_value: 7.2 },
          { metric: "ph", min_value: 7.4, max_value: 8.4 },
          { metric: "salinity", min_value: 28, max_value: 35 },
        ],
      }),
    });
  }
  if (url === "/api/readings/latest") {
    return Promise.resolve({
      ok: true,
      json: async () => ({
        reading: { id: 1, timestamp: new Date().toISOString(), temperature: 26.0, heating_tank_temperature: 40.0, dissolved_oxygen: 7.2, ph: 7.8, salinity: 30.0 },
      }),
    });
  }
  return Promise.resolve({ ok: true, json: async () => ({ notifications: [], unread_count: 0, readings: [] }) });
};

const win = {
  HATCHERY_METRICS: {
    temperature: { label: "Temperature", shortLabel: "Temperature", unit: "°C", min: 15, max: 35, decimals: 1 },
    dissolved_oxygen: { label: "Dissolved Oxygen", shortLabel: "DO", unit: "mg/L", min: 0, max: 10, decimals: 1 },
    salinity: { label: "Salinity", shortLabel: "Salinity", unit: "ppt", min: 0, max: 35, decimals: 1 },
    ph: { label: "pH Level", shortLabel: "pH", unit: "", min: 0, max: 14, decimals: 1 },
  },
  HatcherySound: {
    updateAlarmState: (alerts) => {
      if (alerts && alerts.size > 0) alarmTriggeredCount += 1;
    },
    stopAllAudio: () => {},
  },
  HatcheryMaintenance: {
    isStartupMaintenance: () => false,
    isMaintenanceActive: () => maintenanceActive,
  },
  dispatchEvent: () => {},
  addEventListener: () => {},
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
};

const doc = {
  getElementById: (id) => ids[id] || null,
  querySelector: (sel) => {
    const m = sel.match(/\[data-gauge="([^"]+)"\]/);
    if (m) return gauges[m[1]] || null;
    return null;
  },
  querySelectorAll: () => [],
  addEventListener: (ev, fn) => {
    if (ev === "DOMContentLoaded") domReady = fn;
  },
  activeElement: null,
};

const ctx = vm.createContext({
  window: win,
  document: doc,
  sessionStorage: win.sessionStorage,
  localStorage: win.localStorage,
  io: () => ({ connected: true, on: (ev, fn) => { socketHandlers[ev] = fn; } }),
  fetch: fetchMock,
  CustomEvent: function (type, opts) { this.type = type; this.detail = opts && opts.detail; },
  console,
  setTimeout: () => 0,
  clearTimeout: () => {},
  setInterval: () => 0,
});

vm.runInContext(code, ctx);

(async () => {
  // Start DOMContentLoaded (loadControls is now in-flight!)
  const readyPromise = domReady();

  // While loadControls() is still in-flight, a sensor_update arrives with temperature=26.0 (4C below setpoint 30!)
  socketHandlers.sensor_update({
    id: 1,
    timestamp: new Date().toISOString(),
    temperature: 26.0,
    heating_tank_temperature: 40.0,
    dissolved_oxygen: 7.2,
    ph: 7.8,
    salinity: 30.0,
  });

  // Fix 4: Must NOT have fired Critical modal, alarm sound, or persisted a CRITICAL notification while loadControls is pending!
  assert.strictEqual(ids["alert-modal-overlay"].hidden, true, "Alert modal must stay hidden while loadControls is pending");
  assert.strictEqual(alarmTriggeredCount, 0, "Alarm sound must not trigger while loadControls is pending");
  assert.strictEqual(persistedNotifications.length, 0, "No CRITICAL DB notification while loadControls is pending");

  // Resolve loadControls() and finish init
  resolveControlsFetch();
  await readyPromise;

  // Verify loadControls ran strictly BEFORE loadThresholds
  const idxControls = fetchOrder.indexOf("/api/controls");
  const idxThresholds = fetchOrder.indexOf("/api/thresholds");
  assert.ok(idxControls !== -1 && idxThresholds !== -1 && idxControls < idxThresholds,
    `Expected /api/controls before /api/thresholds, got: ${JSON.stringify(fetchOrder)}`);

  assert.strictEqual(ids["temperature-status"].textContent, "Adjusting",
    "Gauge must immediately show Adjusting once loadControls resolves");
  assert.strictEqual(ids["alert-modal-overlay"].hidden, true, "Alert modal must remain hidden during Adjusting");
  assert.strictEqual(persistedNotifications.length, 0, "Still zero notifications during Adjusting");

  // Fix 3 (Frontend): One single reading inside < 1.0C (29.5C) invokes updateGauge + updateNavStatus + checkAlertTriggers.
  // It must ONLY increment optimalStreak to 1 (not 3!), and a subsequent glitch back to 26.0C must stay Adjusting (not Critical)!
  socketHandlers.sensor_update({
    id: 2,
    timestamp: new Date().toISOString(),
    temperature: 29.5,
    heating_tank_temperature: 40.0,
    dissolved_oxygen: 7.2,
    ph: 7.8,
    salinity: 30.0,
  });
  assert.strictEqual(ids["temperature-status"].textContent, "Adjusting", "1st optimal reading must keep Adjusting");
  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.optimalStreak, 1,
    "Single sensor_update must only increment optimalStreak by 1 (deduplicated across gauge/nav/alerts)");

  // Spike back to 26.0C (Critical diff=4C) -> streak resets, stays Adjusting!
  socketHandlers.sensor_update({
    id: 3,
    timestamp: new Date().toISOString(),
    temperature: 26.0,
    heating_tank_temperature: 40.0,
    dissolved_oxygen: 7.2,
    ph: 7.8,
    salinity: 30.0,
  });
  assert.strictEqual(ids["temperature-status"].textContent, "Adjusting", "Bounce after single spike must stay Adjusting, not Critical");
  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.optimalStreak, 0);

  // While maintenance mode is active, 4 optimal readings must NOT clear Adjusting
  maintenanceActive = true;
  for (let id = 4; id <= 7; id++) {
    socketHandlers.sensor_update({
      id,
      timestamp: new Date().toISOString(),
      temperature: 29.9,
      heating_tank_temperature: 40.0,
      dissolved_oxygen: 7.2,
      ph: 7.8,
      salinity: 30.0,
    });
  }
  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.active, true,
    "Maintenance mode readings must not clear Adjusting");
  maintenanceActive = false;

  // Exiting maintenance mode: 3 genuine consecutive optimal readings now clear Adjusting -> Optimal
  for (let id = 8; id <= 10; id++) {
    socketHandlers.sensor_update({
      id,
      timestamp: new Date().toISOString(),
      temperature: 29.6,
      heating_tank_temperature: 40.0,
      dissolved_oxygen: 7.2,
      ph: 7.8,
      salinity: 30.0,
    });
  }
  assert.strictEqual(win.HatcheryRateOfChange.setpointTrackers.temperature.active, false);
  assert.strictEqual(ids["temperature-status"].textContent, "Optimal");

  console.log("FIX3_AND_FIX4_FRONTEND_PASSED");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", node_script, dashboard_js],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("FIX3_AND_FIX4_FRONTEND_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
