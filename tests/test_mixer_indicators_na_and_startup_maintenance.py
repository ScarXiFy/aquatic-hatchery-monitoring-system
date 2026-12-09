import json
import sqlite3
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
import app.models as models
import app.sensors.simulator as simulator


class TestMixerIndicatorsNAAndStartupMaintenance(unittest.TestCase):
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
    # 1. MIXER ALWAYS ENABLED
    # -------------------------------------------------------------------------
    def test_mixer_always_enabled_during_startup_and_normal_operation(self):
        try:
            self.assertFalse(piUtils.mixerActive)
            piUtils.begin_initial_startup(self.app)
            self.assertTrue(piUtils.mixerActive)
            self.assertTrue(piUtils.mixingFanActive)
            self.assertIsNone(piUtils._mixer_timer)

            # Even if cooling & heating systems are OFF, mixer stays enabled
            piUtils.coolingSystem(False)
            piUtils.heatingSystem(False)
            self.assertTrue(piUtils.mixerActive)
            self.assertIsNone(piUtils._mixer_timer)

            # Running control cycle in normal mode keeps mixer enabled
            piUtils.startupPhase = piUtils.STARTUP_PHASE_RUNNING
            piUtils.mixer(False)
            piUtils.run_automated_control_cycle(
                temperature=26.0,
                temp_setpoint=26.0,
                secondary_temp=26.0,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
            self.assertTrue(piUtils.mixerActive)
            self.assertIsNone(piUtils._mixer_timer)
        finally:
            piUtils.cancel_pump_timers()

    # -------------------------------------------------------------------------
    # 2. HEATER (H) & PELTIER COOLER (C) INDICATORS
    # -------------------------------------------------------------------------
    def test_home_template_and_css_include_heater_and_cooler_indicators(self):
        html = (ROOT / "app" / "templates" / "home.html").read_text()
        css = (ROOT / "app" / "static" / "css" / "dashboard.css").read_text()

        header_start = html.index('id="screen-live"')
        gauge_grid_pos = html.index('class="gauge-grid"', header_start)
        header_section = html[header_start:gauge_grid_pos]

        self.assertIn('id="thermal-indicators"', header_section)
        self.assertIn('id="heater-indicator"', header_section)
        self.assertIn('id="cooler-indicator"', header_section)
        self.assertIn(">H</span>", header_section)
        self.assertIn(">C</span>", header_section)

        self.assertIn(".thermal-indicator {", css)
        self.assertIn("border-radius: 50%;", css[css.index(".thermal-indicator {") : css.index(".thermal-indicator {") + 350])
        self.assertIn(".thermal-indicator-heater.is-on", css)
        self.assertIn("#ef4444", css[css.index(".thermal-indicator-heater.is-on") : css.index(".thermal-indicator-heater.is-on") + 200])
        self.assertIn(".thermal-indicator-cooler.is-on", css)
        self.assertIn("#3b82f6", css[css.index(".thermal-indicator-cooler.is-on") : css.index(".thermal-indicator-cooler.is-on") + 200])

    def test_thermal_indicator_state_in_normal_and_maintenance_modes(self):
        piUtils._set_heater_relay(False)
        piUtils._set_peltiers_relay(False)
        self.assertEqual(piUtils.get_thermal_indicator_state(), {"heater_on": False, "cooler_on": False})

        piUtils._set_heater_relay(True)
        piUtils._set_peltiers_relay(True)
        self.assertEqual(piUtils.get_thermal_indicator_state(), {"heater_on": True, "cooler_on": True})

        res = self.client.get("/api/controls")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["thermal_status"], {"heater_on": True, "cooler_on": True})

        # In maintenance mode, indicators reflect maintenance component states
        piUtils.enter_maintenance_mode()
        piUtils.set_maintenance_component("heater", False)
        piUtils.set_maintenance_component("peltiers", True)
        self.assertEqual(piUtils.get_thermal_indicator_state(), {"heater_on": False, "cooler_on": True})
        piUtils.exit_maintenance_mode()
        self.assertEqual(piUtils.get_thermal_indicator_state(), {"heater_on": True, "cooler_on": True})

    # -------------------------------------------------------------------------
    # 3. SENSOR NOT DETECTED / 85C -> N/A ON GAUGES & SAFE DB/CONTROL HANDLING
    # -------------------------------------------------------------------------
    def test_undetected_sensors_and_85c_persist_and_do_not_crash_controls(self):
        # Simulate legacy DB table with NOT NULL constraints on raw_sensor_readings
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("DROP TABLE IF EXISTS raw_sensor_readings")
        conn.execute(
            """
            CREATE TABLE raw_sensor_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                temperature REAL NOT NULL,
                dissolved_oxygen REAL NOT NULL,
                salinity REAL NOT NULL,
                ph REAL NOT NULL,
                mixing_temperature REAL,
                heating_tank_temperature REAL
            )
            """
        )
        conn.commit()
        conn.close()
        models._calibrations_ensured = False

        # Generate reading with RPi present, main temp = 85.0 (invalid), heating temp = None,
        # pH/DO/salinity failing (not detected)
        with patch.object(simulator, "isRpiPresent", True), \
             patch.object(simulator, "read_temp_sensor", return_value=85.0), \
             patch.object(simulator, "read_secondary_temp_sensor", return_value=None), \
             patch.object(simulator, "read_heating_tank_temp_sensor", return_value=None), \
             patch("app.services.ph_sensor.PHSensorService", side_effect=RuntimeError("No ADS1115")), \
             patch("app.services.do_sensor.DOSensorService", side_effect=RuntimeError("No ADS1115")), \
             patch("app.services.salinity_sensor.SalinitySensorService", side_effect=RuntimeError("No ADS1115")):
            raw = simulator.generate_sensor_reading()

        self.assertIsNone(raw["temperature"])
        self.assertIsNone(raw["heating_tank_temperature"])
        self.assertIsNone(raw["dissolved_oxygen"])
        self.assertIsNone(raw["salinity"])
        self.assertIsNone(raw["ph"])
        self.assertFalse(raw["sensor_status"]["temperature"])
        self.assertFalse(raw["sensor_status"]["heating_tank_temperature"])
        self.assertFalse(raw["sensor_status"]["dissolved_oxygen"])
        self.assertFalse(raw["sensor_status"]["salinity"])
        self.assertFalse(raw["sensor_status"]["ph"])

        saved = models.create_sensor_reading(raw)
        self.assertIsNone(saved["temperature"])
        self.assertIsNone(saved["heating_tank_temperature"])
        self.assertIsNone(saved["dissolved_oxygen"])
        self.assertIsNone(saved["salinity"])
        self.assertIsNone(saved["ph"])
        self.assertFalse(saved["sensor_status"]["temperature"])
        self.assertFalse(saved["sensor_status"]["ph"])

        latest = models.get_latest_reading()
        self.assertIsNone(latest["temperature"])
        self.assertFalse(latest["sensor_status"]["temperature"])
        self.assertFalse(latest["sensor_status"]["ph"])

        # Automated control cycle must handle None / 85C safely without crashing or turning heater on
        piUtils._set_heater_relay(True)
        piUtils.run_automated_control_cycle(
            temperature=None,
            temp_setpoint=26.0,
            secondary_temp=None,
            heating_tank_temp=85.0,
            heating_tank_setpoint=40.0,
            do_level=None,
            do_setpoint=7.2,
        )
        self.assertFalse(piUtils.heaterActive)

    def test_dashboard_js_displays_na_for_undetected_sensors_and_updates_hc_indicators(self):
        js_script = r"""
const fs = require("fs");
const vm = require("vm");

function makeElement(id, attrs = {}) {
  const classes = new Set();
  const styles = {};
  const attrMap = {};
  return {
    id,
    dataset: { ...attrs },
    textContent: "",
    innerHTML: "",
    title: "",
    value: attrs.value ?? "",
    min: attrs.min ?? "",
    max: attrs.max ?? "",
    hidden: false,
    lastChild: { textContent: "" },
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, f) => (f === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (f ? classes.add(c) : classes.delete(c))),
      toArray: () => Array.from(classes),
    },
    style: {
      setProperty: (k, v) => { styles[k] = v; },
      getPropertyValue: (k) => styles[k],
    },
    addEventListener: () => {},
    setAttribute: (k, v) => { attrMap[k] = String(v); },
    getAttribute: (k) => attrMap[k] ?? null,
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

const elementsById = {
  "temperature-value": makeElement("temperature-value"),
  "temperature-status": makeElement("temperature-status"),
  "heating_tank_temperature-value": makeElement("heating_tank_temperature-value"),
  "heating_tank_temperature-status": makeElement("heating_tank_temperature-status"),
  "dissolved_oxygen-value": makeElement("dissolved_oxygen-value"),
  "dissolved_oxygen-status": makeElement("dissolved_oxygen-status"),
  "salinity-value": makeElement("salinity-value"),
  "salinity-status": makeElement("salinity-status"),
  "ph-value": makeElement("ph-value"),
  "ph-status": makeElement("ph-status"),
  "status-indicator-nav": makeElement("status-indicator-nav"),
  "heater-indicator": makeElement("heater-indicator"),
  "cooler-indicator": makeElement("cooler-indicator"),
  "alert-modal-overlay": makeElement("alert-modal-overlay"),
  "alert-modal-body": makeElement("alert-modal-body"),
  "alert-docked-card": makeElement("alert-docked-card"),
};
elementsById["alert-modal-overlay"].hidden = true;
elementsById["alert-docked-card"].hidden = true;

const gaugesBySelector = {
  '[data-gauge="temperature"]': makeElement("g-temp"),
  '[data-gauge="heating_tank_temperature"]': makeElement("g-ht"),
  '[data-gauge="dissolved_oxygen"]': makeElement("g-do"),
  '[data-gauge="salinity"]': makeElement("g-sal"),
  '[data-gauge="ph"]': makeElement("g-ph"),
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

// Set realistic thresholds so we also verify N/A does not trigger false Critical alerts (from Number(null) === 0)
sandbox.window.HatcheryRateOfChange.setThresholds([
  { metric: "temperature", min_value: 26, max_value: 26 },
  { metric: "dissolved_oxygen", min_value: 7.2, max_value: 7.2 },
  { metric: "salinity", min_value: 28, max_value: 35 },
  { metric: "ph", min_value: 7.4, max_value: 8.4 },
]);

// Emit reading where temperature is invalid 85.0, heating tank & pH & DO are not detected, salinity is valid 31.5
socketHandlers.sensor_update({
  timestamp: new Date().toISOString(),
  temperature: 85.0,
  heating_tank_temperature: null,
  dissolved_oxygen: null,
  salinity: 31.5,
  ph: null,
  sensor_status: {
    temperature: false,
    heating_tank_temperature: false,
    dissolved_oxygen: false,
    salinity: true,
    ph: false,
  },
  heater_on: true,
  cooler_on: false,
});

const afterSensorUpdate = {
  tempVal: elementsById["temperature-value"].textContent,
  tempStatus: elementsById["temperature-status"].textContent,
  htVal: elementsById["heating_tank_temperature-value"].textContent,
  doVal: elementsById["dissolved_oxygen-value"].textContent,
  salVal: elementsById["salinity-value"].textContent,
  phVal: elementsById["ph-value"].textContent,
  navStatus: elementsById["status-indicator-nav"].lastChild.textContent.trim(),
  alertOverlayHidden: elementsById["alert-modal-overlay"].hidden,
  heaterOn: elementsById["heater-indicator"].classList.contains("is-on"),
  coolerOn: elementsById["cooler-indicator"].classList.contains("is-on"),
  heaterTitle: elementsById["heater-indicator"].title,
  coolerTitle: elementsById["cooler-indicator"].title,
};

// Toggle thermal indicators via thermal_status_updated
socketHandlers.thermal_status_updated({ heater_on: false, cooler_on: true });
const afterThermalEvent = {
  heaterOn: elementsById["heater-indicator"].classList.contains("is-on"),
  coolerOn: elementsById["cooler-indicator"].classList.contains("is-on"),
  heaterLabel: elementsById["heater-indicator"].getAttribute("aria-label"),
  coolerLabel: elementsById["cooler-indicator"].getAttribute("aria-label"),
};

console.log(JSON.stringify({ afterSensorUpdate, afterThermalEvent }));
"""
        proc = subprocess.run(
            ["node", "-e", js_script, str(ROOT / "app" / "static" / "js" / "dashboard.js")],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)

        s = res["afterSensorUpdate"]
        self.assertEqual(s["tempVal"], "N/A")
        self.assertEqual(s["tempStatus"], "Not Detected")
        self.assertEqual(s["htVal"], "N/A")
        self.assertEqual(s["doVal"], "N/A")
        self.assertEqual(s["phVal"], "N/A")
        self.assertEqual(s["salVal"], "31.5")
        self.assertEqual(s["navStatus"], "Optimal")
        self.assertTrue(s["alertOverlayHidden"])
        self.assertTrue(s["heaterOn"])
        self.assertFalse(s["coolerOn"])
        self.assertEqual(s["heaterTitle"], "Heater: On")
        self.assertEqual(s["coolerTitle"], "Peltier Coolers: Off")

        t = res["afterThermalEvent"]
        self.assertFalse(t["heaterOn"])
        self.assertTrue(t["coolerOn"])
        self.assertEqual(t["heaterLabel"], "Heater: Off")
        self.assertEqual(t["coolerLabel"], "Peltier Coolers: On")

    # -------------------------------------------------------------------------
    # 4. INITIAL STARTUP IN MAINTENANCE MODE WITH MODAL -> RETURN TO NORMAL MODE
    # -------------------------------------------------------------------------
    def test_startup_initializes_in_maintenance_mode_and_starts_normal_operation_on_exit(self):
        try:
            state = piUtils.initialize_system_for_startup(self.app)
            self.assertTrue(state["active"])
            self.assertTrue(state["startup_maintenance"])
            self.assertTrue(piUtils.is_maintenance_mode())
            self.assertTrue(piUtils.is_startup_maintenance_pending())
            # Startup sequence must NOT have begun yet
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_IDLE)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)

            # GET /api/maintenance reports startup_maintenance = True
            res = self.client.get("/api/maintenance")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data["active"])
            self.assertTrue(data["startup_maintenance"])

            # User manually turns ON both pumps in initial maintenance mode to refill tanks
            self.client.post("/api/maintenance/component", json={"component": "heating_pump", "state": True})
            self.client.post("/api/maintenance/component", json={"component": "cooling_pump", "state": True})

            # Pressing "Return to Normal Mode" via API reverts manual pumps to OFF and starts normal operation
            # directly in HEATING_TANK_ADJUST (NO automatic startup tank refill)
            res_exit = self.client.post("/api/maintenance/mode", json={"active": False})
            self.assertEqual(res_exit.status_code, 200)
            exit_data = res_exit.get_json()
            self.assertFalse(exit_data["active"])
            self.assertFalse(exit_data["startup_maintenance"])
            self.assertFalse(piUtils.is_startup_maintenance_pending())
            self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_HEATING_TANK_ADJUST)
            self.assertFalse(piUtils.heatingPumpActive)
            self.assertFalse(piUtils.coolingPumpActive)
            self.assertTrue(piUtils.peltiersActive)
            self.assertTrue(piUtils._peltiers_always_on)
            self.assertTrue(piUtils.mixerActive)
            self.assertEqual(piUtils.heatingValvePosition, 0)
            self.assertEqual(piUtils.coolingValvePosition, 0)
        finally:
            piUtils.cancel_pump_timers()

    def test_maintenance_js_auto_opens_modal_on_startup_shows_refill_notice_and_requires_confirmation(self):
        js_script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

function makeClassList() {
  const set = new Set();
  return {
    add: (...c) => c.forEach((x) => set.add(x)),
    remove: (...c) => c.forEach((x) => set.delete(x)),
    toggle: (c, f) => (f === undefined ? (set.has(c) ? set.delete(c) : set.add(c)) : (f ? set.add(c) : set.delete(c))),
    contains: (c) => set.has(c),
  };
}

function makeButton() {
  const listeners = {};
  return {
    textContent: "",
    disabled: false,
    focused: false,
    classList: makeClassList(),
    focus() { this.focused = true; },
    addEventListener: (ev, fn) => { listeners[ev] = fn; },
    click() { if (listeners.click) return listeners.click(); },
  };
}

const docListeners = {};
const overlay = { hidden: true, addEventListener: () => {} };
const startupNotice = { hidden: true };
const confirmOverlay = { hidden: true, addEventListener: () => {} };
const masterBtn = makeButton();
const confirmCancelBtn = makeButton();
const confirmCloseBtn = makeButton();
const confirmProceedBtn = makeButton();

let modePostCalls = [];
const fetchMock = async (url, opts) => {
  if (url === "/api/maintenance" && !opts) {
    return {
      ok: true,
      json: async () => ({
        active: true,
        startup_maintenance: true,
        components: { heater: false, peltiers: false, heating_valve: 0, cooling_valve: 100, bleed_valve: 0 },
      }),
    };
  }
  if (url === "/api/maintenance/mode" && opts && opts.method === "POST") {
    const body = JSON.parse(opts.body);
    modePostCalls.push(body);
    return {
      ok: true,
      json: async () => ({
        active: body.active,
        startup_maintenance: false,
        components: { heater: false, peltiers: !body.active, heating_valve: 0, cooling_valve: 0, bleed_valve: 0 },
      }),
    };
  }
  return { ok: false, json: async () => ({}) };
};

const elements = {
  "maintenance-modal-overlay": overlay,
  "maintenance-startup-refill-notice": startupNotice,
  "maintenance-mode-toggle-btn": masterBtn,
  "maintenance-exit-confirm-overlay": confirmOverlay,
  "maintenance-exit-confirm-cancel-btn": confirmCancelBtn,
  "maintenance-exit-confirm-close-btn": confirmCloseBtn,
  "maintenance-exit-confirm-proceed-btn": confirmProceedBtn,
};

const documentMock = {
  readyState: "complete",
  getElementById(id) {
    return elements[id] || null;
  },
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: (ev, fn) => { docListeners[ev] = fn; },
};

const windowMock = { addEventListener: () => {} };
const ctx = vm.createContext({
  window: windowMock,
  document: documentMock,
  fetch: fetchMock,
  console,
  Number,
  Math,
  Boolean,
  Object,
  Array,
  Set,
  String,
  JSON,
});

const code = fs.readFileSync(process.argv[1], "utf8");
vm.runInContext(code, ctx);

setTimeout(async () => {
  // 1. Initial load in startup maintenance mode -> modal & refill reminder notice must be displayed
  assert.strictEqual(overlay.hidden, false, "Maintenance modal should auto-open on initial startup");
  assert.strictEqual(startupNotice.hidden, false, "Startup tank refill notice should be visible during initial maintenance mode");
  assert.strictEqual(confirmOverlay.hidden, true, "Exit confirmation dialog should initially be hidden");
  assert.strictEqual(masterBtn.textContent, "Return to Normal Mode");
  assert.strictEqual(windowMock.HatcheryMaintenance.isStartupMaintenance(), true);

  // 2. Clicking "Return to Normal Mode" opens extra confirmation dialog and does NOT POST yet
  await masterBtn.click();
  assert.strictEqual(confirmOverlay.hidden, false, "Confirmation dialog should open when clicking Return to Normal Mode in startup maintenance");
  assert.strictEqual(modePostCalls.length, 0, "Should NOT exit maintenance mode before user confirms");
  assert.strictEqual(overlay.hidden, false, "Maintenance modal should remain open behind confirmation dialog");

  // 3. Clicking Cancel closes confirmation dialog only and keeps maintenance modal open
  confirmCancelBtn.click();
  assert.strictEqual(confirmOverlay.hidden, true, "Cancel should hide confirmation dialog");
  assert.strictEqual(overlay.hidden, false, "Cancel should keep maintenance modal open");
  assert.strictEqual(modePostCalls.length, 0, "Cancel should not call /api/maintenance/mode");

  // 4. Pressing Escape while confirmation dialog is open closes only the confirmation dialog
  await masterBtn.click();
  assert.strictEqual(confirmOverlay.hidden, false);
  docListeners.keydown({ key: "Escape" });
  assert.strictEqual(confirmOverlay.hidden, true, "Escape should close confirmation dialog");
  assert.strictEqual(overlay.hidden, false, "Escape on confirmation dialog should NOT close maintenance modal");

  // 5. Clicking Return to Normal Mode then confirming exits startup maintenance mode & hides notice + modals
  await masterBtn.click();
  assert.strictEqual(confirmOverlay.hidden, false);
  await confirmProceedBtn.click();
  setTimeout(async () => {
    assert.strictEqual(modePostCalls.length, 1, "Confirm proceed should POST /api/maintenance/mode once");
    assert.deepStrictEqual(modePostCalls[0], { active: false });
    assert.strictEqual(confirmOverlay.hidden, true, "Confirmation dialog should be closed after confirming");
    assert.strictEqual(overlay.hidden, true, "Maintenance modal should close after confirming Return to Normal Mode");
    assert.strictEqual(startupNotice.hidden, true, "Startup tank refill notice should hide once normal mode begins");
    assert.strictEqual(masterBtn.textContent, "Enable Maintenance Mode");
    assert.strictEqual(windowMock.HatcheryMaintenance.isStartupMaintenance(), false);

    // 6. Regular (non-startup) maintenance mode should NOT show the startup refill notice or exit confirmation
    await masterBtn.click(); // enable normal maintenance mode
    assert.strictEqual(modePostCalls.length, 2);
    assert.deepStrictEqual(modePostCalls[1], { active: true });
    assert.strictEqual(startupNotice.hidden, true, "Startup refill notice must remain hidden in non-startup maintenance mode");
    await masterBtn.click(); // return to normal mode directly without extra startup confirmation
    assert.strictEqual(confirmOverlay.hidden, true, "Regular maintenance exit should not open startup confirmation");
    assert.strictEqual(modePostCalls.length, 3);
    assert.deepStrictEqual(modePostCalls[2], { active: false });
    console.log("STARTUP_MAINTENANCE_MODAL_FLOW_PASSED");
  }, 20);
}, 20);
"""
        proc = subprocess.run(
            ["node", "-e", js_script, str(ROOT / "app" / "static" / "js" / "maintenance.js")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("STARTUP_MAINTENANCE_MODAL_FLOW_PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
