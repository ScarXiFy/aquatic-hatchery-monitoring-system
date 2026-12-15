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

    def test_cooling_system_keeps_cooling_valve_open_until_minus_half_degree_then_switches_to_heating_valve(self):
        """
        When cooling system is activated (room temp >= setpoint + 0.5 for 3 readings):
        - Cooling valve stays 100% OPEN and heating valve 0% CLOSED while main tank temp drops
          through (setpoint - 0.5, ...), e.g. 26.4C, 26.0C, 25.6C.
        - Once main tank reaches <= setpoint - 0.5 (25.5C), it switches to heating valve 100% OPEN
          continuously (cooling valve 0% CLOSED), while the immersion heater stays OFF.
        """
        for _ in range(3):
            piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertTrue(piUtils.coolingSystemActive)

        # Drops through 26.4C, 26.0C, 25.6C (> 25.5C) -> cooling valve MUST remain 100% OPEN!
        for temp in (26.4, 26.0, 25.6):
            piUtils.applyTemperatureControl(temp, 26.0, tolerance=0.5, room_temp=28.0)
            self.assertEqual(piUtils.coolingValvePosition, 100, f"Cooling valve should remain 100% at {temp}C")
            self.assertEqual(piUtils.heatingValvePosition, 0, f"Heating valve should remain 0% at {temp}C")
            self.assertTrue(piUtils.coolingSystemActive)
            self.assertEqual(piUtils._active_temp_control_mode, "cooling")

        # Reaches -0.5C from setpoint (25.5C) -> switches to heating valve 100% OPEN continuously
        piUtils.applyTemperatureControl(25.5, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertFalse(piUtils.heaterActive)
        self.assertEqual(piUtils._active_temp_control_mode, "cooling_standby")
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")

    def test_cooling_standby_retriggers_cooling_after_three_high_readings(self):
        """
        In cooling standby (heating valve 100% open continuously):
        - Transient readings >= setpoint + 0.5 (< 3) that drop back reset the counter and keep heating valve open.
        - 3 consecutive readings >= setpoint + 0.5 (26.5C) re-open cooling valve 100% and close heating valve 0%.
        """
        for _ in range(3):
            piUtils.applyTemperatureControl(27.0, 26.0, tolerance=0.5, room_temp=28.0)
        piUtils.applyTemperatureControl(25.5, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)

        # 2 high readings then drop -> resets counter, stays on heating valve
        piUtils.applyTemperatureControl(26.6, 26.0, tolerance=0.5, room_temp=28.0)
        piUtils.applyTemperatureControl(26.7, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils._temp_consecutive_high, 0)

        # 3 consecutive readings >= 26.5C -> re-opens cooling valve 100%
        for _ in range(2):
            piUtils.applyTemperatureControl(26.6, 26.0, tolerance=0.5, room_temp=28.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
        piUtils.applyTemperatureControl(26.6, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertTrue(piUtils.coolingSystemActive)

    def test_heating_system_switches_to_cooling_valve_at_setpoint_and_retriggers_at_minus_half(self):
        """
        When heating system is activated (room temp <= setpoint - 0.2 for 3 readings):
        - Heating valve stays 100% OPEN while main tank < setpoint + tolerance (even at 25.6C, 25.9C, 26.0C, 26.4C).
        - Once main tank reaches >= setpoint + tolerance (26.5C with tolerance=0.5), switches to cooling valve 100% OPEN continuously.
        - Re-triggers heating valve 100% after 3 consecutive readings <= setpoint - 0.5 (25.5C).
        """
        for _ in range(3):
            piUtils.applyTemperatureControl(24.0, 26.0, tolerance=0.5, room_temp=23.0)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertTrue(piUtils.heatingSystemActive)

        # Still below setpoint + tolerance (25.6C, 25.9C, 26.0C, 26.4C) -> heating valve stays 100% OPEN
        for temp in (25.6, 25.9, 26.0, 26.4):
            piUtils.applyTemperatureControl(temp, 26.0, tolerance=0.5, room_temp=23.0)
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
            self.assertTrue(piUtils.heatingSystemActive)

        # Reaches setpoint + tolerance (26.5C) -> switches to cooling valve 100% OPEN continuously
        piUtils.applyTemperatureControl(26.5, 26.0, tolerance=0.5, room_temp=23.0)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils._active_temp_control_mode, "heating_standby")

        # Drops to <= 25.5C for 3 readings -> re-opens heating valve 100%
        for _ in range(2):
            piUtils.applyTemperatureControl(25.4, 26.0, tolerance=0.5, room_temp=23.0)
            self.assertEqual(piUtils.coolingValvePosition, 100)
        piUtils.applyTemperatureControl(25.4, 26.0, tolerance=0.5, room_temp=23.0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertTrue(piUtils.heatingSystemActive)

    def test_setpoint_change_via_api_and_direct_calls_switches_focus_between_heating_and_cooling(self):
        """
        Changing the main tank setpoint resets the active thermal system so the new
        room-temp comparison re-establishes heating or cooling mode cleanly.
        """
        # 1. Start in heating mode at setpoint 28.0C (room 25.0C)
        self.client.post("/api/controls/sliders", json={"temperature_setpoint": 28.0})
        for _ in range(3):
            piUtils.applyTemperatureControl(25.0, 28.0, tolerance=0.5, room_temp=25.0)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")
        piUtils.applyTemperatureControl(28.5, 28.0, tolerance=0.5, room_temp=25.0)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertEqual(piUtils.coolingValvePosition, 100)

        # 2. User lowers main tank setpoint via API to 24.0C -> focus resets
        res = self.client.post("/api/controls/sliders", json={"temperature_setpoint": 24.0})
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(piUtils.get_temperature_regulation_focus())

        # Room (26.0C) > 24.5C -> cooling activates
        for _ in range(3):
            piUtils.applyTemperatureControl(27.5, 24.0, tolerance=0.5, room_temp=26.0)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        # Must stay on cooling valve at 24.0C and switch to heating valve at <= 23.5C
        piUtils.applyTemperatureControl(24.0, 24.0, tolerance=0.5, room_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        piUtils.applyTemperatureControl(23.5, 24.0, tolerance=0.5, room_temp=26.0)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils.heatingValvePosition, 100)

        # 3. Direct setpoint raise to 29.0C -> heating mode
        for _ in range(3):
            piUtils.applyTemperatureControl(25.0, 29.0, tolerance=0.5, room_temp=26.0)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "heating")
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertEqual(piUtils.coolingValvePosition, 0)

        # Heating switches to cooling valve at >= 29.5C (setpoint + tolerance)
        piUtils.applyTemperatureControl(29.5, 29.0, tolerance=0.5, room_temp=26.0)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertEqual(piUtils.coolingValvePosition, 100)

    def test_startup_main_adjust_waits_for_minus_half_degree_when_cooling(self):
        """
        During initial startup STARTUP_PHASE_MAIN_ADJUST when cooling is required,
        heating tank adjust is skipped immediately and main tank completes once temp <= setpoint - 0.5.
        """
        piUtils.begin_initial_startup(self.app)

        # Trigger cooling immediately (3 readings with hot room 29.0C & hot main tank 30.0C)
        for _ in range(3):
            piUtils.run_automated_control_cycle(
                temperature=30.0,
                temp_setpoint=26.0,
                room_temp=29.0,
                heating_tank_temp=25.0,
                do_level=7.2,
                do_setpoint=7.2,
            )
        self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertFalse(piUtils._startup_main_temp_ready)

        # At 26.0C (> 25.5C): still cooling, startup NOT finished yet
        piUtils.run_automated_control_cycle(
            temperature=26.0,
            temp_setpoint=26.0,
            room_temp=29.0,
            heating_tank_temp=25.0,
            do_level=7.2,
            do_setpoint=7.2,
        )
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)
        self.assertFalse(piUtils._startup_main_temp_ready)
        self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_MAIN_ADJUST)

        # At 25.5C (<= setpoint - 0.5): switches to heating valve 100% and completes startup!
        piUtils.run_automated_control_cycle(
            temperature=25.5,
            temp_setpoint=26.0,
            room_temp=29.0,
            heating_tank_temp=25.0,
            do_level=7.2,
            do_setpoint=7.2,
        )
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils.heatingValvePosition, 100)
        self.assertTrue(piUtils._startup_main_temp_ready)
        self.assertEqual(piUtils.startupPhase, piUtils.STARTUP_PHASE_RUNNING)

    def test_cooling_refill_cycle_continues_until_minus_half_then_switches_to_heating_valve(self):
        """
        During cooling, the 50s open -> close -> 90s refill -> reopen cycle continues
        until main tank <= setpoint - 0.5, at which point it switches to heating valve 100%.
        """
        orig_open = piUtils.VALVE_OPEN_MAX_DURATION
        orig_refill = piUtils.PUMP_REFILL_DURATION
        piUtils.VALVE_OPEN_MAX_DURATION = 0.06
        piUtils.PUMP_REFILL_DURATION = 0.08
        try:
            for _ in range(3):
                piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, room_temp=28.0)
            self.assertEqual(piUtils.coolingValvePosition, 100)

            # Wait for 50s timeout -> cooling valve closes, cooling pump runs
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # During refill, temp drops to 26.0C (still > 25.5C) -> remains in cooling mode
            piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, room_temp=28.0)
            self.assertEqual(piUtils._active_temp_control_mode, "cooling")
            self.assertEqual(piUtils.coolingValvePosition, 0)

            # Refill completes -> cooling valve MUST reopen to 100%!
            self.assertTrue(self.wait_for(lambda: not piUtils.coolingPumpActive, timeout=0.3))
            self.assertEqual(piUtils.coolingValvePosition, 100)
            self.assertEqual(piUtils.heatingValvePosition, 0)

            # Next timeout starts refill again; temp reaches 25.5C during refill -> switches to heating valve 100%
            self.assertTrue(self.wait_for(lambda: piUtils.coolingPumpActive, timeout=0.3))
            piUtils.applyTemperatureControl(25.5, 26.0, tolerance=0.5, room_temp=28.0)
            self.assertEqual(piUtils._active_temp_control_mode, "cooling_standby")
            self.assertEqual(piUtils.heatingValvePosition, 100)
            self.assertEqual(piUtils.coolingValvePosition, 0)
        finally:
            piUtils.cancel_pump_timers()
            piUtils.VALVE_OPEN_MAX_DURATION = orig_open
            piUtils.PUMP_REFILL_DURATION = orig_refill

    def test_maintenance_mode_preserves_cooling_regulation_focus(self):
        """Entering and exiting maintenance mode preserves active cooling system behavior."""
        for _ in range(3):
            piUtils.applyTemperatureControl(28.0, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        self.assertEqual(piUtils.coolingValvePosition, 100)

        piUtils.enter_maintenance_mode()
        piUtils.exit_maintenance_mode()

        self.assertEqual(piUtils.get_temperature_regulation_focus(), "cooling")
        # Still cooling at 26.0C after exiting maintenance mode
        piUtils.applyTemperatureControl(26.0, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.coolingValvePosition, 100)
        self.assertEqual(piUtils.heatingValvePosition, 0)

        # Reaches 25.5C -> switches to heating valve 100%
        piUtils.applyTemperatureControl(25.5, 26.0, tolerance=0.5, room_temp=28.0)
        self.assertEqual(piUtils.coolingValvePosition, 0)
        self.assertEqual(piUtils.heatingValvePosition, 100)

    def test_trends_section_uses_main_tank_temperature_label(self):
        """Trends section should label the temperature row 'Main Tank Temperature'."""
        root = Path(__file__).resolve().parent.parent
        charts_js = (root / "app" / "static" / "js" / "charts.js").read_text(encoding="utf-8")
        dashboard_js = (root / "app" / "static" / "js" / "dashboard.js").read_text(encoding="utf-8")

        self.assertIn('shortLabel: "Main Tank Temperature"', charts_js)
        self.assertIn("Main Tank Temperature", dashboard_js)


if __name__ == "__main__":
    unittest.main()
