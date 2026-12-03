import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


class TestGaugeSetpointOverlays(unittest.TestCase):
    def test_home_template_includes_setpoint_overlays_only_on_regulated_gauges(self):
        html = (ROOT / "app" / "templates" / "home.html").read_text()

        for metric in ("temperature", "heating_tank_temperature", "dissolved_oxygen"):
            self.assertIn(f'data-gauge-setpoint="{metric}"', html)
            self.assertIn(f'id="{metric}-setpoint-value"', html)

        for metric in ("salinity", "ph"):
            self.assertNotIn(f'data-gauge-setpoint="{metric}"', html)
            self.assertNotIn(f'id="{metric}-setpoint-value"', html)

        self.assertEqual(html.count('class="gauge-setpoint-line"'), 3)

    def test_dashboard_css_styles_orange_setpoint_line_and_label(self):
        css = (ROOT / "app" / "static" / "css" / "dashboard.css").read_text()
        self.assertIn(".gauge-setpoint-arm", css)
        self.assertIn(".gauge-setpoint-line", css)
        self.assertIn(".gauge-setpoint-value", css)
        self.assertIn("background: #f97316;", css)
        self.assertIn("--setpoint-angle", css)

    def test_dashboard_js_updates_setpoint_overlay_angle_and_text(self):
        js_script = r"""
const fs = require("fs");
const vm = require("vm");

function makeElement(id, attrs = {}) {
  const classes = new Set();
  const styles = {};
  const listeners = {};
  const el = {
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
    },
    style: {
      setProperty: (k, v) => { styles[k] = v; },
      getPropertyValue: (k) => styles[k],
    },
    addEventListener: (ev, cb) => {
      if (!listeners[ev]) listeners[ev] = [];
      listeners[ev].push(cb);
    },
    trigger: (ev) => {
      (listeners[ev] || []).forEach((cb) => cb());
    },
    setAttribute: () => {},
    getAttribute: () => null,
    querySelector: (sel) => (attrs.children && attrs.children[sel]) || null,
    querySelectorAll: () => [],
  };
  return el;
}

const tempArm = makeElement("arm-temp");
const htArm = makeElement("arm-ht");
const doArm = makeElement("arm-do");

const elementsById = {
  "temperature-value": makeElement("temperature-value"),
  "temperature-status": makeElement("temperature-status"),
  "temperature-setpoint-value": makeElement("temperature-setpoint-value"),
  "heating_tank_temperature-value": makeElement("heating_tank_temperature-value"),
  "heating_tank_temperature-status": makeElement("heating_tank_temperature-status"),
  "heating_tank_temperature-setpoint-value": makeElement("heating_tank_temperature-setpoint-value"),
  "dissolved_oxygen-value": makeElement("dissolved_oxygen-value"),
  "dissolved_oxygen-status": makeElement("dissolved_oxygen-status"),
  "dissolved_oxygen-setpoint-value": makeElement("dissolved_oxygen-setpoint-value"),
  "temperature_setpoint-output": makeElement("temperature_setpoint-output"),
  "heating_tank_setpoint-output": makeElement("heating_tank_setpoint-output"),
  "heating_tank_setpoint-min": makeElement("heating_tank_setpoint-min"),
  "dissolved_oxygen_setpoint-output": makeElement("dissolved_oxygen_setpoint-output"),
};

const tempSlider = makeElement("s-temp", {
  controlSlider: "temperature_setpoint",
  min: "15",
  max: "35",
  value: "26",
});
const htSlider = makeElement("s-ht", {
  controlSlider: "heating_tank_setpoint",
  min: "27",
  max: "40",
  value: "40",
});
const doSlider = makeElement("s-do", {
  controlSlider: "dissolved_oxygen_setpoint",
  min: "0",
  max: "10",
  value: "7.2",
});

const bySelector = {
  '[data-gauge="temperature"]': makeElement("g-temp", {
    children: { ".gauge-setpoint-arm": tempArm },
  }),
  '[data-gauge="heating_tank_temperature"]': makeElement("g-ht", {
    children: { ".gauge-setpoint-arm": htArm },
  }),
  '[data-gauge="dissolved_oxygen"]': makeElement("g-do", {
    children: { ".gauge-setpoint-arm": doArm },
  }),
  '[data-control-slider="temperature_setpoint"]': tempSlider,
  '[data-control-slider="heating_tank_setpoint"]': htSlider,
  '[data-control-slider="dissolved_oxygen_setpoint"]': doSlider,
};

const socketHandlers = {};
const fakeSocket = {
  connected: true,
  on: (event, cb) => { socketHandlers[event] = cb; },
};

const domReadyCallbacks = [];
const sandbox = {
  console,
  Math,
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
    querySelector: (sel) => bySelector[sel] || null,
    querySelectorAll: (sel) => {
      if (sel === "[data-control-slider]") return [tempSlider, htSlider, doSlider];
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

function snapshot(metric) {
  const g = bySelector[`[data-gauge="${metric}"]`];
  return {
    angle: g.style.getPropertyValue("--setpoint-angle"),
    cos: g.style.getPropertyValue("--setpoint-cos"),
    sin: g.style.getPropertyValue("--setpoint-sin"),
    progress: g.style.getPropertyValue("--gauge-progress"),
    label: elementsById[`${metric}-setpoint-value`].textContent,
    hidden: elementsById[`${metric}-setpoint-value`].hidden,
  };
}

// 1. Initial defaults before any sensor reading arrives
const initial = {
  temperature: snapshot("temperature"),
  heating_tank_temperature: snapshot("heating_tank_temperature"),
  dissolved_oxygen: snapshot("dissolved_oxygen"),
};

// 2. Live reading right at the setpoints -> gauge progress aligns exactly with setpoint angle
socketHandlers.sensor_update({
  timestamp: new Date().toISOString(),
  temperature: 26.0,
  heating_tank_temperature: 40.0,
  dissolved_oxygen: 7.2,
  salinity: 15.0,
  ph: 7.5,
});
const atSetpoint = {
  temperature: snapshot("temperature"),
  heating_tank_temperature: snapshot("heating_tank_temperature"),
  dissolved_oxygen: snapshot("dissolved_oxygen"),
};

// 3. Remote controls_updated shifts setpoints (including edge angles)
const nowMs = Date.now();
socketHandlers.controls_updated({
  sliders: {
    temperature_setpoint: 35,
    heating_tank_setpoint: 38,
    dissolved_oxygen_setpoint: 2.0,
  },
  setpoint_times: { temperature: nowMs, heating_tank_temperature: nowMs, dissolved_oxygen: nowMs },
  is_system_start: { temperature: false, heating_tank_temperature: false, dissolved_oxygen: false },
  adjusting_state: { temperature: true, heating_tank_temperature: true, dissolved_oxygen: true },
});
const afterRemote = {
  temperature: snapshot("temperature"),
  heating_tank_temperature: snapshot("heating_tank_temperature"),
  dissolved_oxygen: snapshot("dissolved_oxygen"),
};

// 4. Local slider input immediately updates overlay text & angle
doSlider.value = "0";
doSlider.trigger("input");
const afterSlider = {
  dissolved_oxygen: snapshot("dissolved_oxygen"),
};

console.log(JSON.stringify({ initial, atSetpoint, afterRemote, afterSlider }));
"""
        dashboard_js = str(ROOT / "app" / "static" / "js" / "dashboard.js")
        proc = subprocess.run(
            ["node", "-e", js_script, dashboard_js],
            capture_output=True,
            text=True,
            check=True,
        )
        res = json.loads(proc.stdout)

        self.assertEqual(res["initial"]["temperature"]["label"], "26°C")
        self.assertEqual(res["initial"]["temperature"]["angle"], "90deg")
        self.assertEqual(res["initial"]["heating_tank_temperature"]["label"], "40°C")
        self.assertEqual(res["initial"]["heating_tank_temperature"]["angle"], "105deg")
        self.assertEqual(res["initial"]["dissolved_oxygen"]["label"], "7.2 mg/L")
        self.assertEqual(res["initial"]["dissolved_oxygen"]["angle"], "90deg")

        for metric in ("temperature", "heating_tank_temperature", "dissolved_oxygen"):
            self.assertEqual(
                res["atSetpoint"][metric]["progress"],
                res["atSetpoint"][metric]["angle"],
            )

        self.assertEqual(res["afterRemote"]["temperature"]["label"], "35°C")
        self.assertEqual(res["afterRemote"]["temperature"]["angle"], "105deg")
        self.assertEqual(res["afterRemote"]["heating_tank_temperature"]["label"], "38°C")
        self.assertEqual(res["afterRemote"]["heating_tank_temperature"]["angle"], "90deg")
        self.assertEqual(res["afterRemote"]["dissolved_oxygen"]["label"], "2.0 mg/L")
        self.assertEqual(res["afterRemote"]["dissolved_oxygen"]["angle"], "45deg")

        self.assertEqual(res["afterSlider"]["dissolved_oxygen"]["label"], "0.0 mg/L")
        self.assertEqual(res["afterSlider"]["dissolved_oxygen"]["angle"], "0deg")


if __name__ == "__main__":
    unittest.main()
