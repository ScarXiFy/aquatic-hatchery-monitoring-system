import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
import app.api.piUtils as piUtils


class TestCoolingFocusExtension(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()
        piUtils.cancel_pump_timers()
        piUtils.heatingValveOpen = False
        piUtils.coolingValveOpen = False
        piUtils.reset_temperature_control_state()
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils._set_heater_relay(False)
        piUtils._set_peltiers_relay(False)
        piUtils.heatingPump(False)
        piUtils.coolingPump(False)
        piUtils.mixer(False)
        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None

    def tearDown(self):
        if piUtils.is_maintenance_mode():
            piUtils.exit_maintenance_mode()
        piUtils.cancel_pump_timers()
        piUtils.heatingValveOpen = False
        piUtils.coolingValveOpen = False
        piUtils.reset_temperature_control_state()
        piUtils.coolingSystem(False)
        piUtils.heatingSystem(False)
        piUtils._set_heater_relay(False)
        piUtils._set_peltiers_relay(False)
        piUtils.heatingPump(False)
        piUtils.coolingPump(False)
        piUtils.mixer(False)
        if piUtils._mixer_timer is not None:
            piUtils._mixer_timer.cancel()
            piUtils._mixer_timer = None
        self.app_context.pop()

    def wait_for(self, condition, timeout=1.0, interval=0.01):
        start = time.time()
        while time.time() - start < timeout:
            if condition():
                return True
            time.sleep(interval)
        return condition()

    def test_cooling_focused_extends_cooling_valve_open_until_at_or_below_setpoint(self):
        """
        When cooling is the primary regulation triggered (cooling-focused):
        - Cooling triggers after 3 consecutive readings >= setpoint + 0.5 (26.5C).
        - Cooling valve remains 100% OPEN and heating valve 0% CLOSED while temp drops
          through (setpoint, setpoint + 0.5), e.g. 26.4C, 26.2C, 26.01C.
        - Once temp <= setpoint (e.g. 26.0C), both valves move to 90% closed (10% open).
        """
        # 3 readings >= 26.5C trigger cooling and lock focus to "cooling"
        for _ in range(3):
            piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, secondary_temp=27.5)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertTrue(piUtils.coolingSystemActive)

        # Drops below +0.5C threshold (26.4C, 26.2C, 26.01C) -> MUST stay in cooling mode!
        for temp in (26.4, 26.2, 26.01):
            piUtils.applyTemperatureControl(temp, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.coolingValvePosition, 100, f"Cooling valve should remain 100% at {temp}C")
            self.assertEqual(piUtils.heatingValvePosition, 0, f"Heating valve should remain 0% at {temp}C")
            self.assertTrue(piUtils.coolingSystemActive)
            self.assertEqual(piUtils._active_temp_control_mode, "cooling")

        # Reaches actual setpoint (26.0C) -> transitions to stable (both valves 90% closed / 10% open)
        piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._active_temp_control_mode, "stable")
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")

    def test_cooling_focused_less_than_setpoint_stabilizes_and_retriggers_when_greater_than_setpoint(self):
        """
        When cooling-focused:
        - Dropping straight below setpoint (e.g. 25.8C, still > 25.5C) stabilizes to 90% closed (10% open).
        - Staying at or below setpoint (e.g. 26.0C) remains at 90% closed.
        - A transient drift > setpoint (< 3 readings) that drops back to <= setpoint resets the counter
          and stays at 90% closed.
        - 3 consecutive readings > setpoint (e.g. 26.1C, 26.2C, 26.1C, even below +0.5C threshold)
          re-enable cooling, which again stays active until <= 26.0C.
        """
        for _ in range(3):
            piUtils.applyTemperatureControl(27.0, 26.0, tolerance=0.5, secondary_temp=26.5)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        # Drop below setpoint (25.8C <= 26.0C and > 25.5C) -> stabilizes to 90% closed (10% open)
        piUtils.applyTemperatureControl(25.8, 26.0, tolerance=0.5, secondary_temp=25.8)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertFalse(piUtils.coolingSystemActive)

        # Exactly at setpoint (26.0C) stays stable at 90% closed (must be strictly > setpoint)
        for _ in range(4):
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertFalse(piUtils.coolingSystemActive)
            self.assertEqual(piUtils._temp_consecutive_high, 0)

        # 2 readings > setpoint then drop back to 26.0C -> resets counter, stays at 90% closed
        piUtils.applyTemperatureControl(26.1, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils._temp_consecutive_high, 1)
        piUtils.applyTemperatureControl(26.2, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils._temp_consecutive_high, 2)
        piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils._temp_consecutive_high, 0)

        # 3 consecutive readings > setpoint (still below +0.5C threshold of 26.5C) re-enable cooling
        for temp in (26.1, 26.2):
            piUtils.applyTemperatureControl(temp, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertFalse(piUtils.coolingSystemActive)
        piUtils.applyTemperatureControl(26.1, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertTrue(piUtils.coolingSystemActive)

        # Re-triggered cooling stays active while > setpoint and stabilizes at <= 26.0C
        piUtils.applyTemperatureControl(26.05, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertFalse(piUtils.coolingSystemActive)

    def test_heating_focused_deactivates_at_minus_half_degree_and_uses_standard_cooling_logic(self):
        """
        When heating is the primary regulation triggered (heating-focused):
        - Heating triggers at <= setpoint - 0.5 (25.5C) after 3 readings.
        - Heating deactivates immediately once > 25.5C (e.g. 25.6C), moving both valves to 90% closed (10% open).
        - Coasting into (26.0, 26.5) stays at 90% closed (10% open).
        - If temp overshoots to >= 26.5C for 3 readings, cooling triggers (cooling=100, heating=0),
          and deactivates immediately once < 26.5C (e.g. 26.4C) following current logic (NOT extended to <= 26.0C).
        """
        for _ in range(3):
            piUtils.applyTemperatureControl(24.0, 26.0, tolerance=0.5, secondary_temp=24.5)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertTrue(piUtils.heatingSystemActive)

        # Past -0.5C from setpoint (25.6C > 25.5C) -> heating deactivates, both valves go to 90% closed (10% open)
        piUtils.applyTemperatureControl(25.6, 26.0, tolerance=0.5, secondary_temp=25.8)
        self.assertFalse(piUtils.heatingSystemActive)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")

        # Coasts above setpoint within +-0.5C (26.2C, 26.4C) -> stays at 90% closed (10% open)
        for temp in (26.0, 26.2, 26.4):
            piUtils.applyTemperatureControl(temp, 26.0, tolerance=0.5, secondary_temp=26.1)
            self.assertEqual(piUtils.heatingValvePosition, 90)
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertFalse(piUtils.coolingSystemActive)

        # Overshoots to >= 26.5C for 3 readings -> cooling triggers, focus remains "heating"
        for _ in range(3):
            piUtils.applyTemperatureControl(26.6, 26.0, tolerance=0.5, secondary_temp=26.5)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertTrue(piUtils.coolingSystemActive)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")

        # Drops to 26.4C (< 26.5C, still > 26.0C) -> deactivates cooling immediately (standard logic)!
        piUtils.applyTemperatureControl(26.4, 26.0, tolerance=0.5, secondary_temp=26.3)
        self.assertFalse(piUtils.coolingSystemActive)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertEqual(piUtils._active_temp_control_mode, "stable")

    def test_setpoint_change_via_api_and_direct_calls_switches_focus_between_heating_and_cooling(self):
        """
        Changing the main tank setpoint resets regulation focus so the new adjustment
        period re-establishes whether it is heating-focused or cooling-focused.
        """
        # 1. Start heating-focused at setpoint 28.0C
        self.client.post("/api/controls/sliders", json={"temperature_setpoint": 28.0})
        for _ in range(3):
            piUtils.applyTemperatureControl(25.0, 28.0, tolerance=0.5, secondary_temp=25.5)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")
        piUtils.applyTemperatureControl(27.6, 28.0, tolerance=0.5, secondary_temp=27.8)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertEqual(piUtils.coolingValvePosition, 90)

        # 2. User lowers main tank setpoint via API to 25.0C -> focus resets
        res = self.client.post("/api/controls/sliders", json={"temperature_setpoint": 25.0})
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(piUtils.get_temperature_regulation_focus())

        # Cooling triggers for new setpoint 25.0C -> focus becomes "cooling"
        for _ in range(3):
            piUtils.applyTemperatureControl(27.5, 25.0, tolerance=0.5, secondary_temp=27.0)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        # Must stay extended at 25.3C (> 25.0C) and stabilize only at <= 25.0C
        piUtils.applyTemperatureControl(25.3, 25.0, tolerance=0.5, secondary_temp=25.2)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        piUtils.applyTemperatureControl(25.0, 25.0, tolerance=0.5, secondary_temp=25.0)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.heatingValvePosition, 90)

        # 3. Direct setpoint raise to 29.0C (even without calling API) resets focus -> heating-focused
        for _ in range(3):
            piUtils.applyTemperatureControl(25.0, 29.0, tolerance=0.5, secondary_temp=25.5)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)

        # Heating deactivates at 28.6C (> 28.5C)
        piUtils.applyTemperatureControl(28.6, 29.0, tolerance=0.5, secondary_temp=28.8)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertEqual(piUtils.coolingValvePosition, 90)

    def test_startup_main_adjust_waits_for_actual_setpoint_when_cooling_focused(self):
        """
        During initial startup STARTUP_PHASE_MAIN_ADJUST, if main tank starts hot (cooling-focused),
        startup must NOT mark main tank ready at +0.3C above setpoint; it waits until <= setpoint.
        """
        piUtils.begin_initial_startup(self.app)
        # Complete heating tank warmup (3 readings >= 39.0C)
        for _ in range(3):
            piUtils.run_automated_control_cycle(
                temperature=30.0,
                temp_setpoint=26.0,
                secondary_temp=29.0,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
        self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

        # Trigger main tank cooling (3 readings at 30.0C)
        for _ in range(3):
            piUtils.run_automated_control_cycle(
                temperature=30.0,
                temp_setpoint=26.0,
                secondary_temp=29.0,
                heating_tank_temp=40.0,
                heating_tank_setpoint=40.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertFalse(piUtils._startup_main_temp_ready)

        # At 26.3C (< +0.5C, > setpoint): still cooling, startup NOT finished yet
        piUtils.run_automated_control_cycle(
            temperature=26.3,
            temp_setpoint=26.0,
            secondary_temp=26.2,
            heating_tank_temp=40.0,
            heating_tank_setpoint=40.0,
            do_level=7.2,
            do_setpoint=7.2,
        )
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertFalse(piUtils._startup_main_temp_ready)
        self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

        # At 26.0C (<= setpoint): stabilizes to 90% closed (10% open) and completes startup!
        piUtils.run_automated_control_cycle(
            temperature=26.0,
            temp_setpoint=26.0,
            secondary_temp=26.0,
            heating_tank_temp=40.0,
            heating_tank_setpoint=40.0,
            do_level=7.2,
            do_setpoint=7.2,
        )
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.heatingValvePosition, 90)
        self.assertTrue(piUtils._startup_main_temp_ready)
        self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_RUNNING)

    def test_cooling_refill_cycle_continues_during_extended_cooling_and_stabilizes_at_setpoint(self):
        """
        During cooling-focused extended cooling (setpoint < temp < setpoint + 0.5),
        the 50s open -> close -> refill -> reopen cycle continues until temp <= setpoint,
        at which point finishing the refill moves both valves to 90% closed.
        """
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.06
        piUtils.PUMP_REFILL_DURATION = 0.08
        try:
            for _ in range(3):
                piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, secondary_temp=27.5)
            self.assertEqual(piUtils.coolingValvePosition, 100)

            # Wait for 50s timeout -> cooling valve closes, cooling pump runs
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # During refill, temp drops to 26.3C (still > 26.0C) -> must remain in cooling mode
            piUtils.applyTemperatureControl(26.3, 26.0, tolerance=0.5, secondary_temp=26.2)
            self.assertEqual(piUtils._active_temp_control_mode, "cooling")
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # Refill completes -> cooling valve MUST reopen to 100% (still > setpoint)!
            self.assertTrue(self.wait_for(lambda: not piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # Next timeout starts refill again; temp reaches 26.0C during refill -> moves to 90% after refill
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive, timeout=0.3))
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
            self.assertEqual(piUtils._active_temp_control_mode, "stable")
            self.assertTrue(self.wait_for(lambda: not piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 90)
            self.assertEqual(piUtils.heatingValvePosition, 90)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill

    def test_maintenance_mode_preserves_cooling_regulation_focus(self):
        """Entering and exiting maintenance mode preserves cooling-focused extended behavior."""
        for _ in range(3):
            piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, secondary_temp=27.5)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)

        piUtils.enter_maintenance_mode()
        piUtils.exit_maintenance_mode()

        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        # Still extends cooling at 26.2C after exiting maintenance mode
        piUtils.applyTemperatureControl(26.2, 26.0, tolerance=0.5, secondary_temp=26.1)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, secondary_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 90)
        self.assertEqual(piUtils.heatingValvePosition, 90)

    def test_trends_section_uses_main_tank_temperature_label(self):
        """Trends section should label the temperature row 'Main Tank Temperature'."""
        root = Path(__file__).resolve().parent.parent
        charts_js = (root / "app" / "static" / "js" / "charts.js").read_text(encoding="utf-8")
        dashboard_js = (root / "app" / "static" / "js" / "dashboard.js").read_text(encoding="utf-8")

        self.assertIn('shortLabel: "Main Tank Temperature"', charts_js)
        self.assertIn("Main Tank Temperature", dashboard_js)


if __name__ == "__main__":
    unittest.main()
