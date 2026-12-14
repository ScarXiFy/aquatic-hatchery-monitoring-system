import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from app import create_app
from app.config import Config
import app.api.routes as api_routes


ROOT = Path(__file__).resolve().parent.parent


class TestHeatingTankGauge(unittest.TestCase):
    def test_home_template_stacks_heating_tank_gauge_under_main_temperature_gauge(self):
        html = (ROOT / "app" / "templates" / "home.html").read_text()

        self.assertIn('class="gauge-column-stacked"', html)
        stack_start = html.index('class="gauge-column-stacked"')
        temp_pos = html.index('data-metric-card="temperature"')
        heating_pos = html.index('data-metric-card="heating_tank_temperature"')
        do_pos = html.index('data-metric-card="dissolved_oxygen"')

        self.assertLess(stack_start, temp_pos)
        self.assertLess(temp_pos, heating_pos)
        self.assertLess(heating_pos, do_pos)

        self.assertIn('data-gauge="heating_tank_temperature"', html)
        self.assertIn('id="heating_tank_temperature-value"', html)
        self.assertIn('id="heating_tank_temperature-status"', html)

    def test_dashboard_css_centers_stacked_temperature_gauges_vertically(self):
        css = (ROOT / "app" / "static" / "css" / "dashboard.css").read_text()
        self.assertIn(".gauge-column-stacked", css)
        block_start = css.index(".gauge-column-stacked")
        block = css[block_start : block_start + 350]
        self.assertIn("display: flex;", block)
        self.assertIn("flex-direction: column;", block)
        self.assertIn("align-items: center;", block)
        self.assertIn("justify-content: center;", block)

    def test_backend_controls_sync_heating_tank_adjusting_state(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"

            class TestConfig(Config):
                TESTING = True
                DATABASE = str(db_path)

            app = create_app(TestConfig)
            client = app.test_client()

            resp = client.get("/api/controls")
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertIn("heating_tank_temperature", data["setpoint_times"])
            self.assertIn("heating_tank_temperature", data["is_system_start"])
            self.assertIn("heating_tank_temperature", data["adjusting_state"])

            # Simulate reaching derived heating tank target (min(38, 26 + 6) = 32.0C) for 3 consecutive readings -> clears adjusting flag
            api_routes.SETPOINT_ADJUSTING["heating_tank_temperature"] = True
            api_routes.IS_SYSTEM_START["heating_tank_temperature"] = True
            api_routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["heating_tank_temperature"] = 0
            for _ in range(api_routes.ADJUSTING_CLEAR_CONSECUTIVE_REQUIRED):
                api_routes.update_adjusting_state_for_reading(
                    {"temperature": 22.0, "room_temperature": 22.0, "heating_tank_temperature": 32.0},
                    targets={"temperature_setpoint": 26.0},
                )
            self.assertFalse(api_routes.SETPOINT_ADJUSTING["heating_tank_temperature"])

            # Heating tank setpoint slider is removed from API sliders
            post_resp = client.post(
                "/api/controls/sliders",
                json={"temperature_setpoint": 26},
            )
            self.assertEqual(post_resp.status_code, 200)
            post_data = post_resp.get_json()
            self.assertNotIn("heating_tank_setpoint", post_data["sliders"])
            self.assertIn("heating_tank_temperature", post_data["adjusting_state"])

            # Legacy heating_tank_temperature threshold row is cleaned up by /api/thresholds
            with app.app_context():
                from app.database import get_db
                db = get_db()
                db.execute(
                    "INSERT OR REPLACE INTO thresholds (metric, min_value, max_value) VALUES ('heating_tank_temperature', 38.0, 38.0)"
                )
                db.commit()
            thresh_resp = client.get("/api/thresholds")
            self.assertEqual(thresh_resp.status_code, 200)
            thresh_metrics = [item["metric"] for item in thresh_resp.get_json()["thresholds"]]
            self.assertNotIn("heating_tank_temperature", thresh_metrics)

    def test_dashboard_js_heating_tank_gauge_display_logic(self):
        js_script = r"""
const fs = require("fs");
const vm = require("vm");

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
      _map: styles,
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
  "heating_tank_setpoint-output": makeElement("heating_tank_setpoint-output"),
  "heating_tank_setpoint-min": makeElement("heating_tank_setpoint-min"),
};

const gaugesBySelector = {
  '[data-gauge="temperature"]': makeElement("g-temp"),
  '[data-gauge="heating_tank_temperature"]': makeElement("g-ht"),
  '[data-control-slider="temperature_setpoint"]': makeElement("s-temp", {
    controlSlider: "temperature_setpoint",
    min: "15",
    max: "35",
    value: "26",
  }),
  '[data-control-slider="heating_tank_setpoint"]': makeElement("s-ht", {
    controlSlider: "heating_tank_setpoint",
    min: "27",
    max: "40",
    value: "40",
  }),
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
  sessionStorage: {
    getItem: (key) => {
      if (key === "hatchery:thresholds") {
        return JSON.stringify([
          { metric: "temperature", min_value: 26, max_value: 26 },
          { metric: "heating_tank_temperature", min_value: 38, max_value: 38 },
          { metric: "dissolved_oxygen", min_value: 7.2, max_value: 7.2 },
        ]);
      }
      return null;
    },
    setItem: () => {},
    removeItem: () => {},
  },
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  fetch: async () => ({ ok: false, json: async () => ({}) }),
  io: () => fakeSocket,
  document: {
    getElementById: (id) => elementsById[id] || null,
    querySelector: (sel) => gaugesBySelector[sel] || null,
    querySelectorAll: (sel) => {
      if (sel === "[data-control-slider]") {
        return [
          gaugesBySelector['[data-control-slider="temperature_setpoint"]'],
          gaugesBySelector['[data-control-slider="heating_tank_setpoint"]'],
        ];
      }
      return [];
    },
    addEventListener: (ev, cb) => {
      if (ev === "DOMContentLoaded") domReadyCallbacks.push(cb);
    },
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

function emitReading(htTemp, mainTemp = 26.0, roomTemp = 26.0) {
  socketHandlers.sensor_update({
    timestamp: new Date().toISOString(),
    temperature: mainTemp,
    room_temperature: roomTemp,
    heating_tank_temperature: htTemp,
    dissolved_oxygen: 7.2,
    salinity: 15.0,
    ph: 7.5,
  });
  return {
    value: elementsById["heating_tank_temperature-value"].textContent,
    status: elementsById["heating_tank_temperature-status"].textContent,
    classes: elementsById["heating_tank_temperature-status"].classList.toArray(),
    color: gaugesBySelector['[data-gauge="heating_tank_temperature"]'].style.getPropertyValue("--gauge-color"),
    progress: gaugesBySelector['[data-gauge="heating_tank_temperature"]'].style.getPropertyValue("--gauge-progress"),
  };
}

// 1. Null reading -> Waiting
const waiting = emitReading(null);

// 2. Fixed gauge range 21..40C (even with stale heating_tank_temperature threshold in storage)
//    and Optimal status up to and including 41.0C
const atMin = emitReading(21.0);
const belowMin = emitReading(19.0);
const atMid = emitReading(30.5);
const optimalRoom = emitReading(25.0);
const optimalWarm = emitReading(37.9);
const optimalAt40 = emitReading(40.0);
const optimalAt41 = emitReading(41.0);

// 3. Warning when > 41C (up to and including 42C) and Critical when > 42C
const warningAt41_1 = emitReading(41.1);
const warningAt42 = emitReading(42.0);
const criticalAt42_1 = emitReading(42.1);

// 4. Startup heating tank adjusting when server indicates heating_tank_temperature adjusting=true
//    Clears to Optimal once >= min(38, main_sp + 6) (32.0C for main_sp 26C) for 3 consecutive readings
const nowMs = Date.now();
socketHandlers.controls_updated({
  sliders: { temperature_setpoint: 26 },
  setpoint_times: { temperature: nowMs, heating_tank_temperature: nowMs, dissolved_oxygen: nowMs },
  is_system_start: { temperature: true, heating_tank_temperature: true, dissolved_oxygen: false },
  adjusting_state: { temperature: true, heating_tank_temperature: true, dissolved_oxygen: false },
});
const adjustingBelowTarget = emitReading(29.0, 23.0, 30.0);
const warningDuringAdjusting = emitReading(41.5, 23.0, 30.0);
const criticalDuringAdjusting = emitReading(42.5, 23.0, 30.0);
emitReading(31.9, 23.0, 30.0);
emitReading(31.9, 23.0, 30.0);
const stillAdjustingBelowTarget = emitReading(31.9, 23.0, 30.0);
emitReading(32.0, 23.0, 30.0);
emitReading(32.0, 23.0, 30.0);
const optimalAtDerivedTarget = emitReading(32.0, 23.0, 30.0);

console.log(JSON.stringify({
  waiting,
  atMin,
  belowMin,
  atMid,
  optimalRoom,
  optimalWarm,
  optimalAt40,
  optimalAt41,
  warningAt41_1,
  warningAt42,
  criticalAt42_1,
  adjustingBelowTarget,
  warningDuringAdjusting,
  criticalDuringAdjusting,
  stillAdjustingBelowTarget,
  optimalAtDerivedTarget,
}));
"""
        dashboard_js = str(ROOT / "app" / "static" / "js" / "dashboard.js")
        proc = subprocess.run(
            ["node", "-e", js_script, dashboard_js],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)

        def parse_deg(deg_str):
            self.assertTrue(deg_str.endswith("deg"), f"Expected deg value, got {deg_str}")
            return float(deg_str[:-3])

        self.assertEqual(res["waiting"]["value"], "--")
        self.assertEqual(res["waiting"]["status"], "Waiting")

        self.assertAlmostEqual(parse_deg(res["atMin"]["progress"]), 0.0, places=3)
        self.assertAlmostEqual(parse_deg(res["belowMin"]["progress"]), 0.0, places=3)
        self.assertAlmostEqual(parse_deg(res["atMid"]["progress"]), 90.0, places=3)
        self.assertAlmostEqual(parse_deg(res["optimalRoom"]["progress"]), ((25.0 - 21.0) / 19.0) * 180.0, places=3)
        self.assertAlmostEqual(parse_deg(res["optimalWarm"]["progress"]), ((37.9 - 21.0) / 19.0) * 180.0, places=3)
        self.assertAlmostEqual(parse_deg(res["optimalAt40"]["progress"]), 180.0, places=3)
        self.assertAlmostEqual(parse_deg(res["optimalAt41"]["progress"]), 180.0, places=3)

        self.assertEqual(res["optimalRoom"]["value"], "25.0")
        self.assertEqual(res["optimalRoom"]["status"], "Optimal")
        self.assertEqual(res["optimalRoom"]["color"], "#10b981")

        self.assertEqual(res["optimalWarm"]["status"], "Optimal")
        self.assertEqual(res["optimalWarm"]["color"], "#10b981")

        self.assertEqual(res["optimalAt40"]["status"], "Optimal")
        self.assertEqual(res["optimalAt40"]["color"], "#10b981")

        self.assertEqual(res["optimalAt41"]["status"], "Optimal")
        self.assertEqual(res["optimalAt41"]["color"], "#10b981")

        self.assertEqual(res["warningAt41_1"]["status"], "Warning")
        self.assertEqual(res["warningAt41_1"]["color"], "#fbbf24")
        self.assertIn("status-warning", res["warningAt41_1"]["classes"])
        self.assertAlmostEqual(parse_deg(res["warningAt41_1"]["progress"]), 180.0, places=3)

        self.assertEqual(res["warningAt42"]["status"], "Warning")
        self.assertEqual(res["warningAt42"]["color"], "#fbbf24")

        self.assertEqual(res["criticalAt42_1"]["status"], "Critical")
        self.assertEqual(res["criticalAt42_1"]["color"], "#ef4444")
        self.assertIn("status-critical", res["criticalAt42_1"]["classes"])
        self.assertAlmostEqual(parse_deg(res["criticalAt42_1"]["progress"]), 180.0, places=3)

        self.assertEqual(res["adjustingBelowTarget"]["status"], "Adjusting")
        self.assertEqual(res["adjustingBelowTarget"]["color"], "#3b82f6")
        self.assertEqual(res["warningDuringAdjusting"]["status"], "Warning")
        self.assertEqual(res["warningDuringAdjusting"]["color"], "#fbbf24")
        self.assertEqual(res["criticalDuringAdjusting"]["status"], "Critical")
        self.assertEqual(res["criticalDuringAdjusting"]["color"], "#ef4444")
        self.assertEqual(res["stillAdjustingBelowTarget"]["status"], "Adjusting")
        self.assertEqual(res["stillAdjustingBelowTarget"]["color"], "#3b82f6")

        self.assertEqual(res["optimalAtDerivedTarget"]["status"], "Optimal")
        self.assertEqual(res["optimalAtDerivedTarget"]["color"], "#10b981")


if __name__ == "__main__":
    unittest.main()
