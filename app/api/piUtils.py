import atexit
import math
import random
import time
import logging
import threading

# Timing configuration for mixing and water pump refill cycles
MIXER_SHUTDOWN_DELAY = 10.0          # Run-on time in seconds for mixer after cooling/heating stops
VALVE_OPEN_MAX_DURATION = 50.0       # Seconds valve stays open before closing to refill tank
PUMP_REFILL_DURATION = 75.0          # Seconds (1m 30s) refill pump runs after 50s valve open
VALVE_90_PUMP_INTERVAL = 200.0       # Seconds (2.5m) valves stay at 90% closed before topping up tanks
VALVE_90_PUMP_RUN_DURATION = 140.0    # Seconds (2.5m) heating & cooling pumps run during 90%-closed top-up
HEATING_PUMP_START_DELAY = VALVE_OPEN_MAX_DURATION
HEATING_PUMP_RUN_DURATION = PUMP_REFILL_DURATION
COOLING_PUMP_START_DELAY = VALVE_OPEN_MAX_DURATION
COOLING_PUMP_RUN_DURATION = PUMP_REFILL_DURATION

# Heating system relay & Mixer motor pins
heatingSystemPin = 26
mixerPin = 5

# Water pump relay control pins (Active-LOW: LOW=ON, HIGH=OFF)
heatingPumpPin = 11               # Water pump directed to the heating tank
coolingPumpPin = 0                # Water pump directed to the cooling tank

# Peltier cooling pins (8 cooling peltier modules)
pel1Pin = 12
pel2Pin = 16
pel3Pin = 20
pel4Pin = 21
pel5Pin = 14
pel6Pin = 15
pel7Pin = 7
pel8Pin = 1
PELTIER_PINS = [pel1Pin, pel2Pin, pel3Pin, pel4Pin, pel5Pin, pel6Pin, pel7Pin, pel8Pin]

# Stepper motor pins for Heating Valve (enable=6, dir=13, pul=19)
heatValveEnablePin = 6
heatValveDirPin = 13
heatValvePulPin = 19
heatingValveEnablePin = heatValveEnablePin
heatingValveDirPin = heatValveDirPin
heatingValvePulPin = heatValvePulPin

# Stepper motor pins for Cooling Valve (enable=25, dir=24, pul=23)
coolValveEnablePin = 25
coolValveDirPin = 24
coolValvePulPin = 23
coolingValveEnablePin = coolValveEnablePin
coolingValveDirPin = coolValveDirPin
coolingValvePulPin = coolValvePulPin

# Stepper valve parameters
VALVE_STEP_AMOUNT = 106
VALVE_STEPS = 106
HEAT_VALVE_STEP_AMOUNT = 180
HEAT_VALVE_STEPS = 180
HEAT_VALVE_OPEN_TO_90_STEPS = 156
HEAT_VALVE_90_FROM_OPEN_TO_CLOSED_STEPS = 46
HEAT_VALVE_CLOSED_TO_90_STEPS = 40
HEAT_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS = 92
HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS = 156
HEAT_VALVE_90_FROM_CLOSED_TO_CLOSED_STEPS = 46

COOL_VALVE_STEP_AMOUNT = 180
COOL_VALVE_STEPS = 180
COOL_VALVE_OPEN_TO_90_STEPS = 138
COOL_VALVE_90_FROM_OPEN_TO_CLOSED_STEPS = 26
COOL_VALVE_CLOSED_TO_90_STEPS = 30
COOL_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS = 92
COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS = 138
COOL_VALVE_90_FROM_CLOSED_TO_CLOSED_STEPS = 24

WATER_VALVE_POSITIONS = (0, 90, 100)  # 0=fully closed, 90=90% closed (small opening), 100=fully open
VALVE_STEP_DELAY = 0.001
VALVE_MULTI_STAGE_DELAY = 1.0  # Seconds to stop after fully opening before moving to the second stage (90%->100%->0% and 0%->100%->90%)

# Water source valve pin
sourceValvePin = 8

# Legacy valve pin aliases (main valve removed, heating/cooling use steppers)
mainValvePin = None
coolingValvePin = None
heatingValvePin = None

# Fans removed from GPIO except mixing (mixerPin = 5)
fan1Pin = None
fan2Pin = None
aeratorFanPin = None
aeratorCoolerFanPin = None

# LED Lighting PWM configuration (MOSFET driver)
ledPWMPin = 18
PWM_PIN = ledPWMPin
LED_PWM_FREQ = 1000          # 1000Hz frequency for flicker-free LED operation
MAX_LUX = 3000

# Dissolved oxygen control pins (2 solenoid valves: GPIO 10 and GPIO 9)
DO_SOLENOID_VALVE_COUNT = 2
doSolenoidValve1 = 10
doSolenoidValve2 = 9
doSolenoidValve3 = None           # Removed; GPIO 11 reassigned to heating tank water pump relay

# Stepper motor pins (Wantai 42bygh610-1 for bleed valve)
bleedValveDirPin = 17
bleedValveStepPin = 27
bleedValveEnablePin = 22

# Stepper motor configuration parameters
STEP_DELAY = 0.001          # 1 ms pulse spacing
STEPS_PER_POSITION = 300     # 50% step rotation per position (0%, 50%, 100%; 600 steps full travel)
BLEED_VALVE_POSITIONS = [0.0, 50.0, 100.0]

isRpiPresent: bool = True
try:
    import RPi.GPIO as GPIO
except:
    isRpiPresent = False
    GPIO = None
    print("RPi module not present...")

isPigpioPresent: bool = True
try:
    import pigpio
except ImportError:
    isPigpioPresent = False
    pigpio = None

CW = GPIO.HIGH if isRpiPresent else 1
CCW = GPIO.LOW if isRpiPresent else 0
HEAT_VALVE_CLOSE_DIR = GPIO.LOW if isRpiPresent else 0   # dir=1 to close heat valve
HEAT_VALVE_OPEN_DIR = GPIO.HIGH if isRpiPresent else 1     # dir=0 to open heat valve
COOL_VALVE_OPEN_DIR = GPIO.LOW if isRpiPresent else 1    # dir=1 to open cooling valve
COOL_VALVE_CLOSE_DIR = GPIO.HIGH if isRpiPresent else 0    # dir=0 to close cooling valve
MOTOR_ENABLE = GPIO.LOW if isRpiPresent else 0
MOTOR_DISABLE = GPIO.HIGH if isRpiPresent else 1

sourceValveOpen = False
drainValveOpen = False
mainValveOpen = False

coolingSystemActive = False
peltiersActive = False
_peltiers_always_on = False
coolingValveOpen = True   # Initial stored value: OPEN (100%) for cooling
coolingValvePosition = 100  # 0 (closed), 90 (90% closed), 100 (fully open)
coolingValve90Origin = None  # "open" or "closed" when at 90% closed
_last_synced_cooling_valve_open = True

heatingSystemActive = False
heatingValveOpen = False  # Initial stored value: CLOSED (0%) for heating
heatingValvePosition = 0   # 0 (closed), 90 (90% closed), 100 (fully open)
heatingValve90Origin = None  # "open" or "closed" when at 90% closed
_last_synced_heating_valve_open = False

heaterActive = False
heatingPumpActive = False
coolingPumpActive = False
mixerActive = False
mixingFanActive = False
last_temp_system = "cooling"  # Tracks last active temperature system ("heating" or "cooling")
_heating_disabled_by_mixing = False
_cooling_disabled_by_mixing = False
_active_temp_control_mode = None  # None, "heating", "cooling", or "stable"
_temp_regulation_focus = None      # None, "heating", or "cooling" (locked by primary regulation after startup/setpoint change)
_last_main_temp_setpoint = None    # Tracks last main tank setpoint to detect setpoint changes

# Initial startup & full adjustment phase state
STARTUP_PHASE_IDLE = "idle"
STARTUP_PHASE_HEATING_TANK_ADJUST = "heating_tank_adjust"
STARTUP_PHASE_MAIN_ADJUST = "main_adjust"
STARTUP_PHASE_RUNNING = "running"

startupPhase = STARTUP_PHASE_IDLE
_startup_heating_tank_ready = False
_startup_main_temp_ready = False
_startup_do_ready = False

# 50-second valve-open / tank-refill cycle state
_valve_open_timer = None
_valve_refill_timer = None
_valve_open_cycle_target = None  # "heating" or "cooling" or None
_valve_open_refill_active = False  # True while both pumps run during 50s open window after 90% -> 100%
_valve_refill_active = None      # "heating" or "cooling" or None
_valve_open_deadline = None
_valve_refill_deadline = None

# 8-minute 90%-closed / 1.5-minute heating & cooling pump top-up cycle state
_valve_90_wait_timer = None
_valve_90_pump_stop_timer = None
_valve_90_pump_active = False
_valve_90_wait_deadline = None
_valve_90_pump_stop_deadline = None

# Heating tank sensor-based control state
HEATING_TANK_MIN_SETPOINT = 27.0
HEATING_TANK_MAX_SETPOINT = 40.0
heatingTankSetpoint = 40.0
HEATING_TANK_TEMP_TOLERANCE = 2.0      # Normal regulation: heater turns OFF at >= setpoint - 2.0C and ON at < setpoint - 2.0C
HEATING_TANK_ADJUSTING_TOLERANCE = 0.5 # Adjusting phase: heater stays/turns ON until >= setpoint - 0.5C
HEATING_TANK_OPTIMAL_TOLERANCE = 1.0   # Adjusting clears once heating tank reaches within 1.0C of setpoint
HEATING_TANK_WARNING_TOLERANCE = 2.5   # Warning alert at >= 2.5C from setpoint
HEATING_TANK_CRITICAL_TOLERANCE = 3.0  # Critical alert at >= 3.0C from setpoint
_heating_tank_adjusting = False
_heating_tank_setpoint_just_set = False
_heating_pump_cooldown_active = False

# Synchronization for mixer, heater, and water pumps
_mixer_timer = None
_mixer_lock = threading.Lock()

_heating_lock = threading.Lock()
_pump_lock = threading.RLock()
_heating_pump_start_timer = None
_heating_pump_stop_timer = None
_cooling_pump_start_timer = None
_cooling_pump_stop_timer = None

doSolenoidValveOpen = False
doBleedValvePercent = 0  # 0-100 %
bleedValveDriverEnabled = False
_dosvcounter = 0
motorInit: bool = False
aeratorFanActive = True if _dosvcounter > 0 else False
aeratorCoolerFanActive = aeratorFanActive

currentLedLux = 0.0
currentLedDutyCycle = 0.0
pigpio_pi = None
ledPwm = None
mosfet = None

# LED Control functions

# Map requested target to an effective target that yields true lux
CALIBRATED_LUX = {
    0.0: 0.0,
    100.0: 77.0,   # 130 Adjust this number until physical sensor reads 100
    500.0: 345.0,   # 730
    1000.0: 700.0, # 1400
    3000.0: 2040.0, # 4500
}

def setDummyLux(target_lux: float):
    """
    Converts a target lux value into a PWM duty cycle (0 to 100)
    and simulates applying it to the MOSFET (PC mode).
    """
    global currentLedLux, currentLedDutyCycle
    try:
        target_lux = float(target_lux)
    except (TypeError, ValueError):
        target_lux = 0.0

    effective_target = CALIBRATED_LUX.get(target_lux, target_lux)
    duty_cycle = (effective_target / MAX_LUX) * 100.0
    duty_cycle = max(0.0, min(100.0, duty_cycle))
    currentLedLux = target_lux
    currentLedDutyCycle = duty_cycle
    print(f"[DUMMY] Lights set to {target_lux} lux ({duty_cycle:.1f}% power)")

setDummyLed = setDummyLux
setDummyLedIntensity = setDummyLux


def setRpiLux(target_lux: float):
    """
    Converts a target lux value into a PWM duty cycle (0 to 100)
    and applies it to the MOSFET using pigpio DMA PWM on PIN 18.
    Falls back to RPi.GPIO software PWM if pigpio daemon is unavailable.
    """
    global currentLedLux, currentLedDutyCycle, pigpio_pi, ledPwm, mosfet
    try:
        target_lux = float(target_lux)
    except (TypeError, ValueError):
        target_lux = 0.0

    effective_target = CALIBRATED_LUX.get(target_lux, target_lux)
    duty_cycle = (effective_target / MAX_LUX) * 100.0
    duty_cycle = max(0.0, min(100.0, duty_cycle))
    currentLedLux = target_lux
    currentLedDutyCycle = duty_cycle

    # Try initializing pigpio if available and not yet connected
    if pigpio_pi is None and isPigpioPresent and pigpio is not None:
        try:
            temp_pi = pigpio.pi()
            if getattr(temp_pi, "connected", False):
                pigpio_pi = temp_pi
                pigpio_pi.set_mode(ledPWMPin, pigpio.OUTPUT)
                pigpio_pi.set_PWM_frequency(ledPWMPin, LED_PWM_FREQ)
                pigpio_pi.set_PWM_range(ledPWMPin, 255)
                ledPwm = pigpio_pi
                mosfet = pigpio_pi
            else:
                logging.warning("[RPI] pigpiod daemon not connected. Run 'sudo pigpiod -t 1' for DMA PWM.")
        except Exception as e:
            logging.error(f"[RPI] Failed to initialize pigpio: {e}")

    if pigpio_pi is not None and getattr(pigpio_pi, "connected", True):
        try:
            pwm_val = int(round((duty_cycle / 100.0) * 255.0))
            pigpio_pi.set_PWM_dutycycle(ledPWMPin, pwm_val)
        except Exception as e:
            logging.error(f"[RPI] Failed to set pigpio DMA PWM duty cycle: {e}")
    elif isRpiPresent and GPIO is not None:
        if ledPwm is None:
            try:
                GPIO.setup(ledPWMPin, GPIO.OUT)
                ledPwm = GPIO.PWM(ledPWMPin, LED_PWM_FREQ)
                ledPwm.start(0)
                mosfet = ledPwm
            except Exception as e:
                logging.error(f"[RPI] Failed to initialize fallback LED PWM: {e}")
        if ledPwm is not None:
            try:
                ledPwm.ChangeDutyCycle(duty_cycle)
            except Exception as e:
                logging.error(f"[RPI] Failed to change fallback LED duty cycle: {e}")
    print(f"[RPI] Lights set to {target_lux} lux ({duty_cycle:.1f}% power)")

setRpiLed = setRpiLux
setRpiLedIntensity = setRpiLux


def set_lux(target_lux: float):
    """
    Converts target lux into duty cycle and applies it to LED PWM on PIN 18.
    Dispatches to setRpiLux if RPi is present, else setDummyLux.
    """
    if isRpiPresent:
        return setRpiLux(target_lux)
    else:
        return setDummyLux(target_lux)

setLedIntensity = set_lux
ledIntensity = set_lux

# DUMMY implementations (PC)

def setDummySourceValveState(isValveOpen: bool):
    global sourceValveOpen
    sourceValveOpen = isValveOpen
    print(f"[DUMMY] source valve -> {sourceValveOpen}")

def setDummyDrainValveState(isValveOpen: bool):
    global drainValveOpen
    drainValveOpen = isValveOpen
    print(f"[DUMMY] drain valve -> {drainValveOpen}")

def setDummyMainValve(isOpen: bool):
    global mainValveOpen
    mainValveOpen = isOpen

# Default main valve pointer (PC mode)
mainValve = setDummyMainValve
mainValveState = setDummyMainValve

def _update_main_valve_state():
    # Mixing tank to main tank valve removed entirely from hardware; track software state
    if not mainValveOpen:
        mainValve(True)

def setDummyMixer(active: bool):
    global mixerActive, mixingFanActive
    mixerActive = active
    mixingFanActive = active
    print(f"[DUMMY] mixer motor -> {'ON' if active else 'OFF'}")

def _emit_thermal_status_update():
    """Broadcast live heater/cooler ON/OFF state to connected Socket.IO clients if available."""
    try:
        from app import socketio
        if socketio:
            socketio.emit("thermal_status_updated", get_thermal_indicator_state())
    except Exception:
        pass


def _setDummyHeaterRelay(active: bool):
    global heaterActive
    desired = bool(active)
    if desired and _heating_tank_sensor_na_lockout:
        print("[SAFETY] Heater enable BLOCKED - heating tank sensor N/A lockout active")
        desired = False
    prev = heaterActive
    heaterActive = desired
    print(f"[DUMMY] heater relay -> {'ON' if heaterActive else 'OFF'}")
    if heaterActive != prev:
        _emit_thermal_status_update()

_set_heater_relay = _setDummyHeaterRelay

def _update_mixer_state():
    """Ensure the mixer remains always enabled during normal operation (no shutoff timer)."""
    global _mixer_timer
    with _mixer_lock:
        if _mixer_timer is not None:
            try:
                _mixer_timer.cancel()
            except Exception:
                pass
            _mixer_timer = None
        if not maintenanceModeActive and not mixerActive:
            mixer(True)

def setDummyHeatingPump(active: bool):
    global heatingPumpActive
    heatingPumpActive = bool(active)
    print(f"[DUMMY] heating tank water pump (GPIO {heatingPumpPin}) -> {'ON' if heatingPumpActive else 'OFF'}")


def setDummyCoolingPump(active: bool):
    global coolingPumpActive
    coolingPumpActive = bool(active)
    print(f"[DUMMY] cooling tank water pump (GPIO {coolingPumpPin}) -> {'ON' if coolingPumpActive else 'OFF'}")


def setRpiHeatingPump(active: bool):
    global heatingPumpActive
    heatingPumpActive = bool(active)
    print(f"[RPI] heating tank water pump (GPIO {heatingPumpPin}) -> {'ON' if heatingPumpActive else 'OFF'}")
    if isRpiPresent and GPIO is not None:
        GPIO.output(heatingPumpPin, GPIO.LOW if heatingPumpActive else GPIO.HIGH)


def setRpiCoolingPump(active: bool):
    global coolingPumpActive
    coolingPumpActive = bool(active)
    print(f"[RPI] cooling tank water pump (GPIO {coolingPumpPin}) -> {'ON' if coolingPumpActive else 'OFF'}")
    if isRpiPresent and GPIO is not None:
        GPIO.output(coolingPumpPin, GPIO.LOW if coolingPumpActive else GPIO.HIGH)


heatingPump = setDummyHeatingPump
setHeatingPump = setDummyHeatingPump
coolingPump = setDummyCoolingPump
setCoolingPump = setDummyCoolingPump


def cancel_pump_timers():
    """Cancel any pending valve-open/refill cycle, 90%-closed top-up, or water pump timers."""
    global _heating_pump_start_timer, _heating_pump_stop_timer
    global _cooling_pump_start_timer, _cooling_pump_stop_timer
    global _valve_open_timer, _valve_refill_timer
    global _valve_open_cycle_target, _valve_open_refill_active, _valve_refill_active
    global _valve_open_deadline, _valve_refill_deadline
    global _valve_90_wait_timer, _valve_90_pump_stop_timer
    global _valve_90_pump_active, _valve_90_wait_deadline, _valve_90_pump_stop_deadline
    with _pump_lock:
        for attr in (
            "_heating_pump_start_timer",
            "_heating_pump_stop_timer",
            "_cooling_pump_start_timer",
            "_cooling_pump_stop_timer",
            "_valve_open_timer",
            "_valve_refill_timer",
            "_valve_90_wait_timer",
            "_valve_90_pump_stop_timer",
        ):
            timer = globals().get(attr)
            if timer is not None:
                try:
                    timer.cancel()
                except Exception:
                    pass
                globals()[attr] = None
        _valve_open_cycle_target = None
        _valve_open_refill_active = False
        _valve_refill_active = None
        _valve_open_deadline = None
        _valve_refill_deadline = None
        _valve_90_pump_active = False
        _valve_90_wait_deadline = None
        _valve_90_pump_stop_deadline = None


def _stop_valve_90_pump_cycle(stop_pumps: bool = True):
    """
    Cancel the 90%-closed top-up wait/run timers.
    If the 1.5-minute top-up pumps are currently running and `stop_pumps` is True,
    turns them OFF (unless held by another cycle).
    """
    global _valve_90_wait_timer, _valve_90_pump_stop_timer
    global _valve_90_pump_active, _valve_90_wait_deadline, _valve_90_pump_stop_deadline
    with _pump_lock:
        if _valve_90_wait_timer is not None:
            try:
                _valve_90_wait_timer.cancel()
            except Exception:
                pass
            _valve_90_wait_timer = None
        _valve_90_wait_deadline = None

        was_active = _valve_90_pump_active
        if _valve_90_pump_stop_timer is not None:
            try:
                _valve_90_pump_stop_timer.cancel()
            except Exception:
                pass
            _valve_90_pump_stop_timer = None
        _valve_90_pump_stop_deadline = None
        _valve_90_pump_active = False

        if was_active and stop_pumps:
            if (
                not _heating_pump_cooldown_active
                and _valve_refill_active != "heating"
                and not _valve_open_refill_active
            ):
                heatingPump(False)
            if (
                _valve_refill_active != "cooling"
                and not _valve_open_refill_active
            ):
                coolingPump(False)


def _on_valve_90_pump_stop():
    """
    Called after VALVE_90_PUMP_RUN_DURATION (1.5 minutes = 90s) of 90%-closed top-up pumping:
    Turns OFF both heating and cooling pumps and starts the VALVE_90_PUMP_INTERVAL wait timer
    if valves remain at 90%.
    """
    global _valve_90_pump_stop_timer, _valve_90_pump_stop_deadline, _valve_90_pump_active
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout or not _valve_90_pump_active:
            return
        _valve_90_pump_stop_timer = None
        _valve_90_pump_stop_deadline = None
        _valve_90_pump_active = False

        if (
            not _heating_pump_cooldown_active
            and _valve_refill_active != "heating"
            and not _valve_open_refill_active
        ):
            heatingPump(False)
        if _valve_refill_active != "cooling" and not _valve_open_refill_active:
            coolingPump(False)
        print(
            f"[CONTROL] 90%-closed {VALVE_90_PUMP_RUN_DURATION}s top-up pump run complete - "
            "heating and cooling pumps turned OFF"
        )

        if _active_temp_control_mode == "stable" and heatingValvePosition == 90 and coolingValvePosition == 90:
            _ensure_valve_90_pump_cycle()


def _start_valve_90_pump_run(run_duration: float = None, reason: str = None):
    """
    Immediately enable BOTH heating and cooling pumps for VALVE_90_PUMP_RUN_DURATION (1m 30s = 90s)
    while both valves are at 90% closed. When finished, `_on_valve_90_pump_stop` turns both pumps
    OFF and starts the `VALVE_90_PUMP_INTERVAL` wait timer if valves are still at 90%.
    """
    global _valve_90_wait_timer, _valve_90_wait_deadline
    global _valve_90_pump_stop_timer, _valve_90_pump_stop_deadline, _valve_90_pump_active
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout:
            return
        if _valve_90_wait_timer is not None:
            try:
                _valve_90_wait_timer.cancel()
            except Exception:
                pass
            _valve_90_wait_timer = None
        _valve_90_wait_deadline = None
        if not (_active_temp_control_mode == "stable" and heatingValvePosition == 90 and coolingValvePosition == 90):
            return

        run_secs = VALVE_90_PUMP_RUN_DURATION if run_duration is None else max(0.0, float(run_duration))
        _valve_90_pump_active = True
        heatingPump(True)
        coolingPump(True)

        if _valve_90_pump_stop_timer is not None:
            try:
                _valve_90_pump_stop_timer.cancel()
            except Exception:
                pass
        _valve_90_pump_stop_deadline = time.monotonic() + run_secs
        _valve_90_pump_stop_timer = threading.Timer(run_secs, _on_valve_90_pump_stop)
        _valve_90_pump_stop_timer.daemon = True
        _valve_90_pump_stop_timer.start()
        if reason:
            print(f"[CONTROL] {reason} - enabling heating & cooling pumps for {run_secs}s (1m 30s)")
        else:
            print(
                f"[CONTROL] Valves at 90% closed for {VALVE_90_PUMP_INTERVAL}s - "
                f"enabling heating & cooling pumps for {run_secs}s (1m 30s)"
            )


def _on_valve_90_pump_start():
    """
    Called when both valves have remained at 90% closed for VALVE_90_PUMP_INTERVAL:
    Enables BOTH heating and cooling pumps for VALVE_90_PUMP_RUN_DURATION (1.5 minutes = 90s), then turns them OFF.
    """
    _start_valve_90_pump_run()


def _ensure_valve_90_pump_cycle(wait_duration: float = None):
    """
    Ensure the wait timer for 90%-closed pump top-up is running.
    Does not reset an already running wait timer or active 1.5-minute top-up run.
    """
    global _valve_90_wait_timer, _valve_90_wait_deadline
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout or _valve_90_pump_active or _valve_90_wait_timer is not None:
            return
        wait_secs = VALVE_90_PUMP_INTERVAL if wait_duration is None else max(0.0, float(wait_duration))
        _valve_90_wait_deadline = time.monotonic() + wait_secs
        _valve_90_wait_timer = threading.Timer(wait_secs, _on_valve_90_pump_start)
        _valve_90_wait_timer.daemon = True
        _valve_90_wait_timer.start()
        print(
            f"[CONTROL] Valves at 90% closed - heating & cooling pumps will top up for "
            f"{VALVE_90_PUMP_RUN_DURATION}s after {wait_secs}s"
        )


def _cancel_valve_open_timer(stop_pumps: bool = True):
    """Cancel only the active 50-second valve-open timer without stopping an in-progress closed-valve refill."""
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline, _valve_open_refill_active
    with _pump_lock:
        if _valve_open_timer is not None:
            try:
                _valve_open_timer.cancel()
            except Exception:
                pass
            _valve_open_timer = None
        _valve_open_cycle_target = None
        _valve_open_deadline = None
        was_open_refilling = _valve_open_refill_active
        _valve_open_refill_active = False
        if was_open_refilling and stop_pumps:
            if (
                not _heating_pump_cooldown_active
                and _valve_refill_active != "heating"
                and not _valve_90_pump_active
            ):
                heatingPump(False)
            if (
                _valve_refill_active != "cooling"
                and not _valve_90_pump_active
            ):
                coolingPump(False)


def _stop_valve_cycle(mode: str = None, stop_refill: bool = True):
    """
    Stop the 50s valve-open timer and (optionally) the closed-valve refill pump cycle
    for `mode` ('heating', 'cooling', or None for both).
    """
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline, _valve_open_refill_active
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline
    with _pump_lock:
        was_open_refilling = False
        if mode is None or _valve_open_cycle_target == mode:
            if _valve_open_timer is not None:
                try:
                    _valve_open_timer.cancel()
                except Exception:
                    pass
                _valve_open_timer = None
            _valve_open_cycle_target = None
            _valve_open_deadline = None
            was_open_refilling = _valve_open_refill_active
            _valve_open_refill_active = False

        if stop_refill and (mode is None or _valve_refill_active == mode):
            was_refilling = _valve_refill_active
            if _valve_refill_timer is not None:
                try:
                    _valve_refill_timer.cancel()
                except Exception:
                    pass
                _valve_refill_timer = None
            _valve_refill_active = None
            _valve_refill_deadline = None
            if was_refilling == "heating" and not _heating_pump_cooldown_active and not _valve_90_pump_active:
                heatingPump(False)
            elif was_refilling == "cooling" and not _valve_90_pump_active:
                coolingPump(False)

        if was_open_refilling:
            if (
                not _heating_pump_cooldown_active
                and _valve_refill_active != "heating"
                and not _valve_90_pump_active
            ):
                heatingPump(False)
            if (
                _valve_refill_active != "cooling"
                and not _valve_90_pump_active
            ):
                coolingPump(False)


def _on_valve_refill_complete(mode: str):
    """
    Called after PUMP_REFILL_DURATION (2m 15s = 135s) of tank refilling:
    Turns off the pump, then reopens the valve to repeat the 50s/135s cycle if the
    main tank still requires heating/cooling, or transitions both valves to 90% closed
    if the main tank temperature stabilized during the refill.
    """
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout or _valve_refill_active != mode:
            return
        _valve_refill_timer = None
        _valve_refill_active = None
        _valve_refill_deadline = None

        if mode == "heating":
            if not _heating_pump_cooldown_active:
                heatingPump(False)
            print(f"[CONTROL] Heating tank {PUMP_REFILL_DURATION}s refill complete - pump turned OFF")
        else:
            coolingPump(False)
            print(f"[CONTROL] Cooling tank {PUMP_REFILL_DURATION}s refill complete - pump turned OFF")

        if _active_temp_control_mode == "heating":
            setCoolingValvePosition(0)
            setHeatingValvePosition(100)
            _ensure_valve_open_cycle("heating")
            print(
                f"[CONTROL] Main tank still requires heating - reopening heating valve "
                f"(next refill check in {VALVE_OPEN_MAX_DURATION}s)"
            )
        elif _active_temp_control_mode == "cooling":
            setHeatingValvePosition(0)
            setCoolingValvePosition(100)
            _ensure_valve_open_cycle("cooling")
            print(
                f"[CONTROL] Main tank still requires cooling - reopening cooling valve "
                f"(next refill check in {VALVE_OPEN_MAX_DURATION}s)"
            )
        elif _active_temp_control_mode == "stable":
            setHeatingValvePosition(90)
            setCoolingValvePosition(90)
            _ensure_valve_90_pump_cycle()
            print("[CONTROL] Main tank stabilized during refill - setting both heating and cooling valves to 90% closed")


def _on_valve_open_timeout(mode: str):
    """
    Called when a heating/cooling valve has remained fully open for VALVE_OPEN_MAX_DURATION (50s)
    without the main tank temperature reaching its setpoint:
    Closes the valve fully, turns ON the corresponding tank pump for PUMP_REFILL_DURATION,
    turns OFF the inactive tank's pump if both pumps were refilling during the 50s open window,
    then turns the pump OFF and reopens the valve to repeat until setpoint is met.
    """
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline, _valve_open_refill_active
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout:
            return
        if _valve_open_cycle_target != mode or _active_temp_control_mode != mode:
            return
        _valve_open_timer = None
        _valve_open_cycle_target = None
        _valve_open_deadline = None
        was_open_refilling = _valve_open_refill_active
        _valve_open_refill_active = False

        if mode == "heating":
            print(
                f"[CONTROL] Heating valve open for {VALVE_OPEN_MAX_DURATION}s without meeting setpoint - "
                f"closing heating valve and running heating pump for {PUMP_REFILL_DURATION}s"
            )
            if was_open_refilling:
                coolingPump(False)
            setHeatingValvePosition(0)
            _valve_refill_active = "heating"
            heatingPump(True)
        else:
            print(
                f"[CONTROL] Cooling valve open for {VALVE_OPEN_MAX_DURATION}s without meeting setpoint - "
                f"closing cooling valve and running cooling pump for {PUMP_REFILL_DURATION}s"
            )
            if was_open_refilling and not _heating_pump_cooldown_active:
                heatingPump(False)
            setCoolingValvePosition(0)
            _valve_refill_active = "cooling"
            coolingPump(True)

        if _valve_refill_timer is not None:
            try:
                _valve_refill_timer.cancel()
            except Exception:
                pass
        _valve_refill_deadline = time.monotonic() + PUMP_REFILL_DURATION
        _valve_refill_timer = threading.Timer(PUMP_REFILL_DURATION, _on_valve_refill_complete, args=(mode,))
        _valve_refill_timer.daemon = True
        _valve_refill_timer.start()


def _ensure_valve_open_cycle(mode: str, duration: float = None, run_pumps_during_open: bool = False):
    """
    Ensure the 50-second valve-open timer is running for `mode` ('heating' or 'cooling').
    Does not reset an already running timer for the same mode.
    When `run_pumps_during_open` is True (e.g. transitioning from 90% closed to 100% open),
    runs BOTH heating and cooling pumps throughout the 50-second open period until timeout.
    """
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline, _valve_open_refill_active
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout or _valve_refill_active == mode:
            return
        if _valve_open_cycle_target == mode and _valve_open_timer is not None:
            return
        if _valve_open_timer is not None:
            try:
                _valve_open_timer.cancel()
            except Exception:
                pass
            _valve_open_timer = None
        wait_secs = VALVE_OPEN_MAX_DURATION if duration is None else max(0.0, float(duration))
        _valve_open_cycle_target = mode
        _valve_open_deadline = time.monotonic() + wait_secs
        if run_pumps_during_open:
            _valve_open_refill_active = True
            heatingPump(True)
            coolingPump(True)
        elif _valve_open_refill_active:
            _valve_open_refill_active = False
            if (
                not _heating_pump_cooldown_active
                and _valve_refill_active != "heating"
                and not _valve_90_pump_active
            ):
                heatingPump(False)
            if (
                _valve_refill_active != "cooling"
                and not _valve_90_pump_active
            ):
                coolingPump(False)
        _valve_open_timer = threading.Timer(wait_secs, _on_valve_open_timeout, args=(mode,))
        _valve_open_timer.daemon = True
        _valve_open_timer.start()
        if run_pumps_during_open:
            print(
                f"[CONTROL] {mode.capitalize()} valve opened from 90% closed - running heating & cooling pumps "
                f"for {wait_secs}s open window before {PUMP_REFILL_DURATION}s refill"
            )
        else:
            print(
                f"[CONTROL] {mode.capitalize()} valve fully opened - will close and refill for "
                f"{PUMP_REFILL_DURATION}s if setpoint not met within {wait_secs}s"
            )


def _schedule_heating_pump_after_valve_open():
    """Compatibility helper that starts the 50s open -> close -> 135s refill cycle for heating."""
    _ensure_valve_open_cycle("heating")


def _schedule_cooling_pump_after_valve_open():
    """Compatibility helper that starts the 50s open -> close -> 135s refill cycle for cooling."""
    _ensure_valve_open_cycle("cooling")

def setRpiMixer(active: bool):
    global mixerActive, mixingFanActive
    mixerActive = active
    mixingFanActive = active
    print(f"[RPI] mixer motor -> {'ON' if active else 'OFF'}")
    if isRpiPresent and GPIO is not None:
        GPIO.output(mixerPin, GPIO.LOW if active else GPIO.HIGH)

setMixer = setRpiMixer

def _setRpiHeaterRelay(active: bool):
    global heaterActive
    desired = bool(active)
    if desired and _heating_tank_sensor_na_lockout:
        print("[SAFETY][RPI] Heater enable BLOCKED - heating tank sensor N/A lockout active")
        desired = False
    prev = heaterActive
    heaterActive = desired
    print(f"[RPI] heater relay -> {'ON' if heaterActive else 'OFF'}")
    if isRpiPresent and GPIO is not None:
        GPIO.output(heatingSystemPin, GPIO.HIGH if heaterActive else GPIO.LOW)
    if heaterActive != prev:
        _emit_thermal_status_update()

def setRpiMainValve(isOpen: bool):
    global mainValveOpen
    mainValveOpen = isOpen

setMainValve = setRpiMainValve

def setRpiSourceValveState(isValveOpen: bool):
    global sourceValveOpen
    sourceValveOpen = isValveOpen
    print(f"[RPI] source valve -> {sourceValveOpen}")
    if isRpiPresent and GPIO is not None:
        GPIO.output(sourceValvePin, GPIO.LOW if sourceValveOpen else GPIO.HIGH)

setSourceValve = setRpiSourceValveState

def setRpiDrainValveState(isValveOpen: bool):
    global drainValveOpen
    drainValveOpen = isValveOpen
    print(f"[RPI] drain valve -> {drainValveOpen}")

setDrainValve = setRpiDrainValveState

_valve_motor_lock = threading.Lock()

def _step_valve_motor(enable_pin: int, dir_pin: int, pul_pin: int, direction, steps: int = VALVE_STEP_AMOUNT):
    """
    Steps a valve stepper motor driver:
    - enable_pin: active LOW (MOTOR_ENABLE during motion, MOTOR_DISABLE when idle)
    - dir_pin: CW (close) or CCW (open)
    - pul_pin: step pulse pin
    """
    if not (isRpiPresent and GPIO is not None):
        return
    with _valve_motor_lock:
        try:
            GPIO.output(enable_pin, MOTOR_ENABLE)
            GPIO.output(dir_pin, direction)
            time.sleep(0.100)
            for _ in range(steps):
                GPIO.output(pul_pin, GPIO.HIGH)
                time.sleep(VALVE_STEP_DELAY)
                GPIO.output(pul_pin, GPIO.LOW)
                time.sleep(VALVE_STEP_DELAY)
        except Exception as e:
            logging.error(f"[RPI] GPIO failure during valve motor movement on pin {pul_pin}: {e}")
            print(f"[RPI] GPIO failure during valve motor movement on pin {pul_pin}: {e}")
        finally:
            try:
                GPIO.output(enable_pin, MOTOR_DISABLE)
            except Exception as e:
                logging.error(f"[RPI] Failed to disable valve motor on enable pin {enable_pin}: {e}")

def _validate_water_valve_position(value) -> int:
    """
    Validate a discrete heating/cooling valve position (0, 90, or 100).
    - 0   : fully closed
    - 90  : 90% closed (small opening for constant water flow)
    - 100 : fully open
    Raises ValueError for invalid values (including booleans).
    """
    if isinstance(value, bool):
        raise ValueError("Valve position must be one of 0, 90, 100")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Valve position must be one of 0, 90, 100") from exc
    for pos in WATER_VALVE_POSITIONS:
        if abs(numeric - pos) < 1e-6:
            return int(pos)
    raise ValueError("Valve position must be one of 0, 90, 100")


def _encode_water_valve_db_state(position: int, origin: str = None) -> int:
    """Encode valve position + 90%-origin to motor_state integer (0=closed, 1=open, 2=90% from closed, 3=90% from open)."""
    if position == 0:
        return 0
    if position == 100:
        return 1
    return 3 if origin == "open" else 2


def _decode_water_valve_db_state(saved_val, default_pos: int):
    """Decode motor_state integer back to (position, origin_90)."""
    if saved_val is None:
        return default_pos, None
    val = int(saved_val)
    if val == 0:
        return 0, None
    if val in (1, 100):
        return 100, None
    if val == 3:
        return 90, "open"
    if val in (2, 90):
        return 90, "closed"
    return default_pos, None


def _sync_valve_position_from_legacy_flag(valve: str):
    """
    Sync `heatingValvePosition` / `coolingValvePosition` if external code or a test
    mutated the legacy boolean `heatingValveOpen` / `coolingValveOpen` directly.
    """
    global heatingValvePosition, heatingValve90Origin, _last_synced_heating_valve_open
    global coolingValvePosition, coolingValve90Origin, _last_synced_cooling_valve_open
    if valve == "heating":
        if bool(heatingValveOpen) != bool(_last_synced_heating_valve_open):
            heatingValvePosition = 100 if heatingValveOpen else 0
            heatingValve90Origin = None
            _last_synced_heating_valve_open = bool(heatingValveOpen)
    elif valve == "cooling":
        if bool(coolingValveOpen) != bool(_last_synced_cooling_valve_open):
            coolingValvePosition = 100 if coolingValveOpen else 0
            coolingValve90Origin = None
            _last_synced_cooling_valve_open = bool(coolingValveOpen)


def _compute_water_valve_move(valve: str, current_pos: int, target_pos: int, origin_90: str = None):
    """
    Compute a single (direction, steps, new_origin_90) step move for a heating or cooling
    stepper valve between positions {0 (closed), 90 (90% closed), 100 (fully open)}.

    Note: Multi-stage transitions (90% closed -> fully closed via 100%, and
    fully closed -> 90% closed / 10% open via 100%) are expanded by `_compute_water_valve_moves`.
    """
    if current_pos == target_pos:
        return None, 0, origin_90

    if valve == "heating":
        open_dir = HEAT_VALVE_OPEN_DIR
        close_dir = HEAT_VALVE_CLOSE_DIR
        full_steps = HEAT_VALVE_STEP_AMOUNT
        open_to_90 = HEAT_VALVE_OPEN_TO_90_STEPS
        from_open_90_to_closed = HEAT_VALVE_90_FROM_OPEN_TO_CLOSED_STEPS
        from_open_90_to_open = HEAT_VALVE_90_FROM_OPEN_TO_OPEN_STEPS
        closed_to_90 = HEAT_VALVE_CLOSED_TO_90_STEPS
        from_closed_90_to_open = HEAT_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS
        from_closed_90_to_closed = HEAT_VALVE_90_FROM_CLOSED_TO_CLOSED_STEPS
    elif valve == "cooling":
        open_dir = COOL_VALVE_OPEN_DIR
        close_dir = COOL_VALVE_CLOSE_DIR
        full_steps = COOL_VALVE_STEP_AMOUNT
        open_to_90 = COOL_VALVE_OPEN_TO_90_STEPS
        from_open_90_to_closed = COOL_VALVE_90_FROM_OPEN_TO_CLOSED_STEPS
        from_open_90_to_open = COOL_VALVE_90_FROM_OPEN_TO_OPEN_STEPS
        closed_to_90 = COOL_VALVE_CLOSED_TO_90_STEPS
        from_closed_90_to_open = COOL_VALVE_90_FROM_CLOSED_TO_OPEN_STEPS
        from_closed_90_to_closed = COOL_VALVE_90_FROM_CLOSED_TO_CLOSED_STEPS
    else:
        raise ValueError(f"Unknown valve type: {valve}")

    if current_pos == 100 and target_pos == 0:
        return close_dir, full_steps, None
    if current_pos == 0 and target_pos == 100:
        return open_dir, full_steps, None
    if current_pos == 100 and target_pos == 90:
        return close_dir, open_to_90, "open"
    if current_pos == 0 and target_pos == 90:
        return open_dir, closed_to_90, "closed"
    if current_pos == 90 and target_pos == 0:
        if origin_90 == "open":
            return close_dir, from_open_90_to_closed, None
        return close_dir, from_closed_90_to_closed, None
    if current_pos == 90 and target_pos == 100:
        if origin_90 == "closed":
            return open_dir, from_closed_90_to_open, None
        return open_dir, from_open_90_to_open, None

    raise ValueError(f"Unsupported transition {current_pos} -> {target_pos}")


def _compute_water_valve_moves(valve: str, current_pos: int, target_pos: int, origin_90: str = None):
    """
    Compute the ordered sequence of stepper moves [(from_pos, to_pos, direction, steps), ...]
    and final 90%-origin for moving a heating or cooling stepper valve between
    positions {0 (closed), 90 (90% closed), 100 (fully open)}.

    Multi-stage transitions via fully open (100%):
    - 90% closed -> fully closed (90 -> 0): opens fully (90 -> 100) then closes fully (100 -> 0).
    - fully closed -> 90% closed / 10% open (0 -> 90): opens fully (0 -> 100) then moves to 90% closed (100 -> 90).
    """
    if current_pos == target_pos:
        return [], origin_90

    if current_pos == 90 and target_pos == 0:
        open_dir, open_steps, _ = _compute_water_valve_move(valve, 90, 100, origin_90)
        close_dir, close_steps, new_origin = _compute_water_valve_move(valve, 100, 0, None)
        return [
            (90, 100, open_dir, open_steps),
            (100, 0, close_dir, close_steps),
        ], new_origin

    if current_pos == 0 and target_pos == 90:
        open_dir, open_steps, _ = _compute_water_valve_move(valve, 0, 100, None)
        close_dir, close_steps, new_origin = _compute_water_valve_move(valve, 100, 90, None)
        return [
            (0, 100, open_dir, open_steps),
            (100, 90, close_dir, close_steps),
        ], new_origin

    direction, steps, new_origin = _compute_water_valve_move(valve, current_pos, target_pos, origin_90)
    if steps == 0:
        return [], new_origin
    return [(current_pos, target_pos, direction, steps)], new_origin


def _water_valve_label(pos: int) -> str:
    if pos == 100:
        return "OPEN (100%)"
    if pos == 90:
        return "90% CLOSED"
    return "CLOSED (0%)"


def setRpiCoolingValvePosition(target_position: int):
    global coolingValveOpen, coolingValvePosition, coolingValve90Origin, _last_synced_cooling_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("cooling")
    moves, new_origin = _compute_water_valve_moves(
        "cooling", coolingValvePosition, target_pos, coolingValve90Origin
    )
    if not moves:
        return
    for idx, (from_pos, to_pos, direction, steps) in enumerate(moves):
        action_str = f"OPENING (dir={COOL_VALVE_OPEN_DIR})" if direction == COOL_VALVE_OPEN_DIR else f"CLOSING (dir={COOL_VALVE_CLOSE_DIR})"
        print(
            f"[RPI] cooling valve stepper -> {action_str} {steps} steps "
            f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
        )
        if isRpiPresent and GPIO is not None:
            _step_valve_motor(coolValveEnablePin, coolValveDirPin, coolValvePulPin, direction, steps)
        coolingValvePosition = to_pos
        coolingValve90Origin = new_origin if to_pos == target_pos else None
        coolingValveOpen = (to_pos == 100)
        _last_synced_cooling_valve_open = coolingValveOpen
        if idx < len(moves) - 1 and isRpiPresent and GPIO is not None and VALVE_MULTI_STAGE_DELAY > 0:
            time.sleep(VALVE_MULTI_STAGE_DELAY)
    try:
        from app.models import save_motor_state
        save_motor_state("cooling_valve", _encode_water_valve_db_state(coolingValvePosition, coolingValve90Origin))
    except Exception:
        pass


def setDummyCoolingValvePosition(target_position: int):
    global coolingValveOpen, coolingValvePosition, coolingValve90Origin, _last_synced_cooling_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("cooling")
    moves, new_origin = _compute_water_valve_moves(
        "cooling", coolingValvePosition, target_pos, coolingValve90Origin
    )
    if not moves:
        return
    for from_pos, to_pos, direction, steps in moves:
        coolingValvePosition = to_pos
        coolingValve90Origin = new_origin if to_pos == target_pos else None
        coolingValveOpen = (to_pos == 100)
        _last_synced_cooling_valve_open = coolingValveOpen
        dir_str = f"dir={direction}"
        print(
            f"[DUMMY] cooling valve stepper -> {_water_valve_label(from_pos)} -> "
            f"{_water_valve_label(to_pos)} ({dir_str}, {steps} steps)"
        )
    try:
        from app.models import save_motor_state
        save_motor_state("cooling_valve", _encode_water_valve_db_state(coolingValvePosition, coolingValve90Origin))
    except Exception:
        pass


def setCoolingValvePosition(target_position: int):
    if isRpiPresent:
        return setRpiCoolingValvePosition(target_position)
    return setDummyCoolingValvePosition(target_position)


def setRpiCoolingValve(isOpen: bool):
    setRpiCoolingValvePosition(100 if isOpen else 0)

setCoolingValve = setRpiCoolingValve


def setRpiHeatingValvePosition(target_position: int):
    global heatingValveOpen, heatingValvePosition, heatingValve90Origin, _last_synced_heating_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("heating")
    moves, new_origin = _compute_water_valve_moves(
        "heating", heatingValvePosition, target_pos, heatingValve90Origin
    )
    if not moves:
        return
    for idx, (from_pos, to_pos, direction, steps) in enumerate(moves):
        action_str = f"OPENING (dir={HEAT_VALVE_OPEN_DIR})" if direction == HEAT_VALVE_OPEN_DIR else f"CLOSING (dir={HEAT_VALVE_CLOSE_DIR})"
        print(
            f"[RPI] heating valve stepper -> {action_str} {steps} steps "
            f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
        )
        if isRpiPresent and GPIO is not None:
            _step_valve_motor(heatValveEnablePin, heatValveDirPin, heatValvePulPin, direction, steps)
        heatingValvePosition = to_pos
        heatingValve90Origin = new_origin if to_pos == target_pos else None
        heatingValveOpen = (to_pos == 100)
        _last_synced_heating_valve_open = heatingValveOpen
        if idx < len(moves) - 1 and isRpiPresent and GPIO is not None and VALVE_MULTI_STAGE_DELAY > 0:
            time.sleep(VALVE_MULTI_STAGE_DELAY)
    try:
        from app.models import save_motor_state
        save_motor_state("heating_valve", _encode_water_valve_db_state(heatingValvePosition, heatingValve90Origin))
    except Exception:
        pass


def setDummyHeatingValvePosition(target_position: int):
    global heatingValveOpen, heatingValvePosition, heatingValve90Origin, _last_synced_heating_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("heating")
    moves, new_origin = _compute_water_valve_moves(
        "heating", heatingValvePosition, target_pos, heatingValve90Origin
    )
    if not moves:
        return
    for from_pos, to_pos, direction, steps in moves:
        heatingValvePosition = to_pos
        heatingValve90Origin = new_origin if to_pos == target_pos else None
        heatingValveOpen = (to_pos == 100)
        _last_synced_heating_valve_open = heatingValveOpen
        dir_str = f"dir={direction}"
        print(
            f"[DUMMY] heating valve stepper -> {_water_valve_label(from_pos)} -> "
            f"{_water_valve_label(to_pos)} ({dir_str}, {steps} steps)"
        )
    try:
        from app.models import save_motor_state
        save_motor_state("heating_valve", _encode_water_valve_db_state(heatingValvePosition, heatingValve90Origin))
    except Exception:
        pass


def setHeatingValvePosition(target_position: int):
    if isRpiPresent:
        return setRpiHeatingValvePosition(target_position)
    return setDummyHeatingValvePosition(target_position)


def setRpiHeatingValve(isOpen: bool):
    setRpiHeatingValvePosition(100 if isOpen else 0)

setHeatingValve = setRpiHeatingValve


def _set_peltiers_relay(active: bool):
    """Directly control all 8 cooling peltier module relays (Active-LOW: LOW=ON, HIGH=OFF)."""
    global peltiersActive
    prev = peltiersActive
    peltiersActive = bool(active)
    if isRpiPresent and GPIO is not None:
        print(f"[RPI] cooling peltiers (8 modules) -> {'ON' if peltiersActive else 'OFF'}")
        for pin in PELTIER_PINS:
            GPIO.output(pin, GPIO.LOW if peltiersActive else GPIO.HIGH)
    else:
        print(f"[DUMMY] cooling peltiers (8 modules) -> {'ON' if peltiersActive else 'OFF'}")
    if peltiersActive != prev:
        _emit_thermal_status_update()


# Temperature
def setDummyCoolingSystem(active: bool):
    global coolingSystemActive
    coolingSystemActive = bool(active)
    effective_peltiers = True if _peltiers_always_on else coolingSystemActive
    _set_peltiers_relay(effective_peltiers)
    print(f"[DUMMY] cooling system (8 peltiers) -> {'ON' if effective_peltiers else 'OFF'}")
    _update_mixer_state()
    _update_main_valve_state()


def setRpiCoolingSystem(active: bool):
    global coolingSystemActive
    coolingSystemActive = bool(active)
    effective_peltiers = True if _peltiers_always_on else coolingSystemActive
    _set_peltiers_relay(effective_peltiers)
    _update_mixer_state()
    _update_main_valve_state()

setCoolingSystem = setDummyCoolingSystem


def setDummyCoolingValve(isOpen: bool):
    setDummyCoolingValvePosition(100 if isOpen else 0)


def setDummyHeatingSystem(active: bool):
    global heatingSystemActive
    with _heating_lock:
        heatingSystemActive = active
        print(f"[DUMMY] heating system -> {'ON' if active else 'OFF'}")
        _update_mixer_state()
        _update_main_valve_state()


def setDummyHeatingValve(isOpen: bool):
    setDummyHeatingValvePosition(100 if isOpen else 0)

# Dissolved oxygen & aerator cooler fan (software tracking only; fan removed from GPIO)
def setDummyAeratorFan(active: bool):
    global aeratorFanActive, aeratorCoolerFanActive
    aeratorFanActive = active
    aeratorCoolerFanActive = active

def setRpiAeratorFan(active: bool):
    global aeratorFanActive, aeratorCoolerFanActive
    aeratorFanActive = active
    aeratorCoolerFanActive = active

setAeratorFan = setRpiAeratorFan
setAeratorCoolerFan = setRpiAeratorFan

def _update_aerator_fan_state():
    """
    Ensure the aerator cooler fan state is tracked when at least one
    aerator solenoid valve is turned on (_dosvcounter > 0), and disabled otherwise.
    Note: Hardware fan has been removed from GPIO.
    """
    fan_needed = _dosvcounter > 0
    setAeratorFan(fan_needed)

def setDummyDoSolenoidValve(isOpen: bool):
    global _dosvcounter, doSolenoidValveOpen
    if isOpen:
        _dosvcounter += 1
    else:
        _dosvcounter -= 1
    _dosvcounter = max(0, min(DO_SOLENOID_VALVE_COUNT, _dosvcounter))
    doSolenoidValveOpen = (_dosvcounter > 0)
    print(f"[DUMMY] DO solenoid valves open: {_dosvcounter}/{DO_SOLENOID_VALVE_COUNT}")
    _update_aerator_fan_state()

def setRpiDoSolenoidValve(isOpen: bool):
    global doSolenoidValveOpen, _dosvcounter
    if isOpen is True:
        _dosvcounter += 1
    else:
        _dosvcounter -= 1
    if _dosvcounter > DO_SOLENOID_VALVE_COUNT:
        print(f"[RPI] MAX valves OPEN -> {_dosvcounter}")
        _dosvcounter = DO_SOLENOID_VALVE_COUNT
    elif _dosvcounter < 0:
        print(f"[RPI] ALL valves CLOSED -> {_dosvcounter}")
        _dosvcounter = 0

    doSolenoidValveOpen = (_dosvcounter > 0)

    if isRpiPresent and GPIO is not None:
        print(f"[RPI] DO solenoid valve -> {isOpen}")
        print(f"[RPI] DO solenoid valves open: {_dosvcounter}/{DO_SOLENOID_VALVE_COUNT}")
        if _dosvcounter == 2:
            GPIO.output(doSolenoidValve1, GPIO.LOW)
            GPIO.output(doSolenoidValve2, GPIO.LOW)
        elif _dosvcounter == 1:
            GPIO.output(doSolenoidValve1, GPIO.LOW)
            GPIO.output(doSolenoidValve2, GPIO.HIGH)
        elif _dosvcounter == 0:
            GPIO.output(doSolenoidValve1, GPIO.HIGH)
            GPIO.output(doSolenoidValve2, GPIO.HIGH)
    else:
        print(f"[DUMMY] DO solenoid valves open: {_dosvcounter}/{DO_SOLENOID_VALVE_COUNT}")

    _update_aerator_fan_state()

setDoSolenoidValve = setRpiDoSolenoidValve
doSolenoidValve = setDoSolenoidValve

def setDoSolenoidValveCount(count: int):
    """
    Directly set the number of open aerator solenoid valves (0 to 2).
    Automatically updates the cooler fan state.
    """
    global _dosvcounter, doSolenoidValveOpen
    count = max(0, min(DO_SOLENOID_VALVE_COUNT, int(count)))
    _dosvcounter = count
    doSolenoidValveOpen = (_dosvcounter > 0)
    if isRpiPresent and GPIO is not None:
        if _dosvcounter == 2:
            GPIO.output(doSolenoidValve1, GPIO.LOW)
            GPIO.output(doSolenoidValve2, GPIO.LOW)
        elif _dosvcounter == 1:
            GPIO.output(doSolenoidValve1, GPIO.LOW)
            GPIO.output(doSolenoidValve2, GPIO.HIGH)
        elif _dosvcounter == 0:
            GPIO.output(doSolenoidValve1, GPIO.HIGH)
            GPIO.output(doSolenoidValve2, GPIO.HIGH)
    else:
        print(f"[DUMMY] DO solenoid valves open: {_dosvcounter}/{DO_SOLENOID_VALVE_COUNT}")
    _update_aerator_fan_state()

def setDummyDoBleedValve(percent: float):
    global doBleedValvePercent
    doBleedValvePercent = max(0.0, min(100.0, percent))
    print(f"[DUMMY] DO bleed valve (stepper) -> {doBleedValvePercent:.1f}%")


def enableBleedValveMotor():
    """Enable the stepper motor driver (LOW = enabled)."""
    global bleedValveDriverEnabled
    bleedValveDriverEnabled = True
    if isRpiPresent and GPIO is not None:
        try:
            GPIO.output(bleedValveEnablePin, GPIO.LOW)
            print("[RPI] Bleed valve motor driver ENABLED (pin LOW)")
        except Exception as e:
            logging.error(f"[RPI] Failed to enable bleed valve motor driver: {e}")
    else:
        print("[DUMMY] Bleed valve motor driver ENABLED")


def disableBleedValveMotor():
    """Disable the stepper motor driver (HIGH = disabled)."""
    global bleedValveDriverEnabled
    bleedValveDriverEnabled = False
    if isRpiPresent and GPIO is not None:
        try:
            GPIO.output(bleedValveEnablePin, GPIO.HIGH)
            print("[RPI] Bleed valve motor driver DISABLED (pin HIGH)")
        except Exception as e:
            logging.error(f"[RPI] Failed to disable bleed valve motor driver: {e}")
    else:
        print("[DUMMY] Bleed valve motor driver DISABLED")


def initializeLed(app=None):
    """
    Initialize LED on startup. Reads stored led_intensity from DB
    and applies it using set_lux.
    """
    def _do_init():
        try:
            from app.models import get_control_settings
            settings = get_control_settings()
            target_lux = settings.get("led_intensity", 1000.0)
            set_lux(target_lux)
            prefix = "[RPI]" if isRpiPresent else "[DUMMY]"
            print(f"{prefix} LED restored to {target_lux} lux")
        except Exception as e:
            logging.warning(f"Failed to initialize LED setting from DB: {e}")

    if app is not None:
        with app.app_context():
            _do_init()
    else:
        try:
            from flask import current_app
            if current_app:
                _do_init()
            else:
                _do_init()
        except Exception:
            _do_init()


def initializeValveMotorStates(app=None):
    """
    Initializes and restores motor opening status for heating and cooling valves from DB.
    Initial defaults stored:
      - Heating valve: Closed (0 -> 0%)
      - Cooling valve: Open (1 -> 100%)
    Supports 3 positions: 0 (closed), 90 (90% closed), 100 (fully open) and persists
    the 90%-closed approach origin so step counts remain physically accurate.
    """
    global coolingValveOpen, coolingValvePosition, coolingValve90Origin, _last_synced_cooling_valve_open
    global heatingValveOpen, heatingValvePosition, heatingValve90Origin, _last_synced_heating_valve_open

    def _do_init():
        global coolingValveOpen, coolingValvePosition, coolingValve90Origin, _last_synced_cooling_valve_open
        global heatingValveOpen, heatingValvePosition, heatingValve90Origin, _last_synced_heating_valve_open
        try:
            from app.models import load_motor_state, init_motor_state
            init_motor_state()
            saved_cool = load_motor_state("cooling_valve")
            cool_pos, cool_origin = _decode_water_valve_db_state(saved_cool, default_pos=100)
            coolingValvePosition = cool_pos
            coolingValve90Origin = cool_origin
            coolingValveOpen = (cool_pos == 100)
            _last_synced_cooling_valve_open = coolingValveOpen

            saved_heat = load_motor_state("heating_valve")
            heat_pos, heat_origin = _decode_water_valve_db_state(saved_heat, default_pos=0)
            heatingValvePosition = heat_pos
            heatingValve90Origin = heat_origin
            heatingValveOpen = (heat_pos == 100)
            _last_synced_heating_valve_open = heatingValveOpen

            prefix = "[RPI]" if isRpiPresent else "[DUMMY]"
            print(
                f"{prefix} Valve motor opening status initialized: "
                f"cooling={_water_valve_label(coolingValvePosition)}, "
                f"heating={_water_valve_label(heatingValvePosition)}"
            )
        except Exception as e:
            logging.warning(f"Could not restore valve motor states: {e}")

    if app is not None:
        with app.app_context():
            _do_init()
    else:
        try:
            from flask import current_app
            if current_app:
                _do_init()
            else:
                _do_init()
        except Exception:
            _do_init()


def initializeBleedValveMotor(app=None):
    """
    Initialize bleed valve stepper motor on startup. Reads stored motor position from DB
    and restores that as the current valve position without adjusting physical motor movement.
    Sets motorInit = True.
    """
    global motorInit, doBleedValvePercent

    def _do_init():
        global motorInit, doBleedValvePercent
        from app.models import load_motor_state

        disableBleedValveMotor()

        saved_pos = load_motor_state("bleed_valve")
        if saved_pos is None or not isinstance(saved_pos, int):
            saved_pos = 0

        saved_pos = max(0, min(len(BLEED_VALVE_POSITIONS) - 1, saved_pos))
        doBleedValvePercent = BLEED_VALVE_POSITIONS[saved_pos]

        motorInit = True
        prefix = "[RPI]" if isRpiPresent else "[DUMMY]"
        print(f"{prefix} Bleed valve motor restored to position {saved_pos} ({doBleedValvePercent:.1f}%) without physical movement")

    if app is not None:
        with app.app_context():
            _do_init()
    else:
        try:
            from flask import current_app
            if current_app:
                _do_init()
            else:
                _do_init()
        except Exception:
            _do_init()


def setDoBleedValveMotor(target_percent: float):
    """
    Control Wantai 42bygh610-1 stepper motor for the bleed valve across 3 discrete positions:
    0%, 50%, and 100%.
    Enables the driver only during stepping and disables it immediately afterward.
    """
    global doBleedValvePercent, bleedValveDriverEnabled

    if not motorInit:
        logging.critical("[RPI] Bleed valve motor not initialized! Movement skipped.")
        print("[RPI] CRITICAL: Bleed valve motor not initialized! Movement skipped.")
        return

    positions = BLEED_VALVE_POSITIONS
    target_percent_clamped = max(0.0, min(100.0, target_percent))
    target_level = min(range(len(positions)), key=lambda i: abs(positions[i] - target_percent_clamped))

    if not isRpiPresent:
        setDummyDoBleedValve(target_percent)
        try:
            from app.models import save_motor_state
            save_motor_state("bleed_valve", target_level)
        except Exception:
            pass
        return

    current_level = min(range(len(positions)), key=lambda i: abs(positions[i] - doBleedValvePercent))

    if current_level == target_level:
        print(f"[RPI] Bleed valve already at target position ({positions[target_level]:.1f}%)")
        return

    level_diff = target_level - current_level
    direction = CCW if level_diff > 0 else CW
    num_positions = abs(level_diff)
    total_steps = num_positions * STEPS_PER_POSITION

    print(f"[RPI] Bleed valve moving to {target_percent}%")

    moved = False
    with _valve_motor_lock:
        try:
            GPIO.output(bleedValveEnablePin, GPIO.LOW)
            bleedValveDriverEnabled = True
            GPIO.output(bleedValveDirPin, direction)
            time.sleep(0.005)
            for _ in range(total_steps):
                GPIO.output(bleedValveStepPin, GPIO.HIGH)
                time.sleep(STEP_DELAY)
                GPIO.output(bleedValveStepPin, GPIO.LOW)
                time.sleep(STEP_DELAY)
            moved = True
        except Exception as e:
            logging.error(f"[RPI] GPIO failure during bleed valve motor movement: {e}")
            print(f"[RPI] GPIO failure during bleed valve motor movement: {e}")
        finally:
            try:
                GPIO.output(bleedValveEnablePin, GPIO.HIGH)
            except Exception as e:
                logging.error(f"[RPI] Failed to disable bleed valve motor driver: {e}")
            bleedValveDriverEnabled = False

    if moved:
        doBleedValvePercent = positions[target_level]
        try:
            from app.models import save_motor_state
            save_motor_state("bleed_valve", target_level)
        except Exception as e:
            logging.warning(f"Failed to persist motor state: {e}")
        print(f"[RPI] Bleed valve reached {doBleedValvePercent:.1f}%")



# default assignments (PC mode)
sourceValveState = setDummySourceValveState
drainValveState = setDummyDrainValveState
mainValve = setDummyMainValve
mainValveState = setDummyMainValve

coolingSystem = setDummyCoolingSystem
coolingValve = setDummyCoolingValve
heatingSystem = setDummyHeatingSystem
heatingValve = setDummyHeatingValve
mixer = setDummyMixer
mixingFan = setDummyMixer
setMixingFan = setDummyMixer
aeratorFan = setDummyAeratorFan
aeratorCoolerFan = setDummyAeratorFan

doSolenoidValve = setDummyDoSolenoidValve
doBleedValve = setDummyDoBleedValve

# RPi implementations (GPIO mode)
if isRpiPresent:
    GPIO.setmode(GPIO.BCM)
    GPIO.setwarnings(False)

    # Source water valve (Active-LOW: LOW=open, HIGH=closed)
    GPIO.setup(sourceValvePin, GPIO.OUT, initial=GPIO.HIGH)

    # 8 Peltier cooling modules (Active-LOW: LOW=ON, HIGH=OFF)
    for pin in PELTIER_PINS:
        GPIO.setup(pin, GPIO.OUT, initial=GPIO.HIGH)

    # Heating system (heater relay)
    GPIO.setup(heatingSystemPin, GPIO.OUT, initial=GPIO.LOW)

    # Mixer motor (Active-LOW: LOW=ON, HIGH=OFF)
    GPIO.setup(mixerPin, GPIO.OUT, initial=GPIO.HIGH)

    # Water pump relays for heating tank (GPIO 11) and cooling tank (GPIO 0) (Active-LOW: LOW=ON, HIGH=OFF)
    GPIO.setup(heatingPumpPin, GPIO.OUT, initial=GPIO.HIGH)
    GPIO.setup(coolingPumpPin, GPIO.OUT, initial=GPIO.HIGH)

    # Dissolved oxygen aerator solenoid valves (2 valves: GPIO 10, GPIO 9)
    GPIO.setup(doSolenoidValve1, GPIO.OUT, initial=GPIO.LOW if _dosvcounter >= 1 else GPIO.HIGH)
    GPIO.setup(doSolenoidValve2, GPIO.OUT, initial=GPIO.LOW if _dosvcounter >= 2 else GPIO.HIGH)

    # Stepper motor pins for Heating Valve (enable=6, dir=13, pul=19)
    # Keep driver disabled (HIGH) when idle; enabled only during stepping
    GPIO.setup(heatValveEnablePin, GPIO.OUT, initial=MOTOR_DISABLE)
    GPIO.setup(heatValveDirPin, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(heatValvePulPin, GPIO.OUT, initial=GPIO.LOW)
    GPIO.output(heatValveEnablePin, MOTOR_DISABLE)

    # Stepper motor pins for Cooling Valve (enable=25, dir=24, pul=23)
    # Keep driver disabled (HIGH) when idle; enabled only during stepping
    GPIO.setup(coolValveEnablePin, GPIO.OUT, initial=MOTOR_DISABLE)
    GPIO.setup(coolValveDirPin, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(coolValvePulPin, GPIO.OUT, initial=GPIO.LOW)
    GPIO.output(coolValveEnablePin, MOTOR_DISABLE)
    # Initialize LED PWM via pigpio DMA PWM
    if isPigpioPresent and pigpio is not None:
        try:
            temp_pi = pigpio.pi()
            if getattr(temp_pi, "connected", False):
                pigpio_pi = temp_pi
                pigpio_pi.set_mode(ledPWMPin, pigpio.OUTPUT)
                pigpio_pi.set_PWM_frequency(ledPWMPin, LED_PWM_FREQ)
                pigpio_pi.set_PWM_range(ledPWMPin, 255)
                pigpio_pi.set_PWM_dutycycle(ledPWMPin, 0)
                ledPwm = pigpio_pi
                mosfet = pigpio_pi
                print(f"[RPI] pigpio DMA PWM initialized on PIN {ledPWMPin} ({LED_PWM_FREQ}Hz)")
            else:
                logging.warning("[RPI] pigpio daemon not running. Run 'sudo pigpiod -t 1' for flicker-free LED.")
        except Exception as e:
            logging.error(f"[RPI] Failed to initialize pigpio for LED: {e}")

    # Fallback to RPi.GPIO software PWM if pigpio is not active
    if pigpio_pi is None:
        GPIO.setup(ledPWMPin, GPIO.OUT)
        try:
            ledPwm = GPIO.PWM(ledPWMPin, LED_PWM_FREQ)
            ledPwm.start(0)  # Start at 0% brightness
            mosfet = ledPwm
        except Exception as e:
            ledPwm = None
            mosfet = None
            logging.error(f"[RPI] Failed to initialize fallback LED PWM: {e}")

    # Stepper motor (Wantai 42bygh610-1) setup for bleed valve
    # Keep driver disabled (HIGH) when idle; enabled only during stepping
    GPIO.setup(bleedValveDirPin, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(bleedValveStepPin, GPIO.OUT, initial=GPIO.LOW)
    GPIO.setup(bleedValveEnablePin, GPIO.OUT, initial=MOTOR_DISABLE)
    GPIO.output(bleedValveEnablePin, MOTOR_DISABLE)  # Disable driver when idle (HIGH = disabled)
    bleedValveDriverEnabled = False

    setSourceValveState = setRpiSourceValveState
    setDrainValveState = setRpiDrainValveState

    setMainValve = setRpiMainValve
    setMixer = setRpiMixer
    _set_heater_relay = _setRpiHeaterRelay

    setCoolingSystem = setRpiCoolingSystem
    setCoolingValve = setRpiCoolingValve

    def setHeatingSystem(active: bool):
        global heatingSystemActive
        with _heating_lock:
            heatingSystemActive = active
            print(f"[RPI] heating system -> {'ON' if active else 'OFF'}")
            _update_mixer_state()
            _update_main_valve_state()

    setHeatingValve = setRpiHeatingValve
    setHeatingPump = setRpiHeatingPump
    setCoolingPump = setRpiCoolingPump
    setAeratorFan = setRpiAeratorFan
    setAeratorCoolerFan = setRpiAeratorFan
    setDoSolenoidValve = setRpiDoSolenoidValve

    # override with RPi implementations
    sourceValveState = setSourceValveState
    drainValveState = setDrainValveState
    mainValve = setMainValve
    mainValveState = setMainValve
    coolingSystem = setCoolingSystem
    coolingValve = setCoolingValve
    heatingSystem = setHeatingSystem
    heatingValve = setHeatingValve
    heatingPump = setHeatingPump
    coolingPump = setCoolingPump
    mixer = setMixer
    mixingFan = setMixer
    setMixingFan = setMixer
    aeratorFan = setAeratorFan
    aeratorCoolerFan = setAeratorFan
    doSolenoidValve = setDoSolenoidValve
    doBleedValve = setDoBleedValveMotor


# -----------------------Control logic-----------------------
# Default tolerances:
#   Temperature      : +-0.5 °C
#   Dissolved Oxygen : +-0.3 mg/L

TEMP_TOLERANCE = 0.5   # degC either side of setpoint
DO_TOLERANCE   = 0.3   # mg/L either side of setpoint
DO_TRIG_INTERVAL = 30.0
_last_do_trig_time = 0.0

TEMP_CONSECUTIVE_REQUIRED = 3
_temp_consecutive_high = 0
_temp_consecutive_low = 0
_heating_tank_consecutive_low = 0
_heating_tank_consecutive_at_or_above = 0
_heating_tank_consecutive_optimal = 0
_heating_tank_consecutive_high = 0

# Consecutive N/A (sensor undetected / invalid 85.0C) safety lockout state
_heating_tank_consecutive_na = 0
_heating_tank_sensor_na_lockout = False
_main_temp_consecutive_na = 0
_main_temp_sensor_na_lockout = False


def _is_invalid_temp_reading(value) -> bool:
    """Return True if a temperature reading is missing/N/A, non-numeric, non-finite, or DS18B20 power-on reset (85.0C)."""
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, str):
        cleaned = value.strip().upper()
        if cleaned in ("", "N/A", "NA", "NONE", "NAN"):
            return True
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return True
    if not math.isfinite(numeric):
        return True
    if abs(numeric - 85.0) < 0.01:
        return True
    return False


def is_heating_tank_sensor_locked_out() -> bool:
    """Return True while the heater is locked out due to 3+ consecutive N/A heating tank sensor readings."""
    return bool(_heating_tank_sensor_na_lockout)


def is_main_temp_sensor_locked_out() -> bool:
    """Return True while heating/cooling valves are closed due to 3+ consecutive N/A main tank sensor readings."""
    return bool(_main_temp_sensor_na_lockout)


def _track_heating_tank_sensor_na(heating_tank_temp, consecutive_required: int = TEMP_CONSECUTIVE_REQUIRED) -> bool:
    """
    Track consecutive N/A readings for the heating tank sensor.
    Returns True if `heating_tank_temp` is invalid/N/A (and updates lockout state), False if valid.
    """
    global _heating_tank_consecutive_na, _heating_tank_sensor_na_lockout
    if _is_invalid_temp_reading(heating_tank_temp):
        _heating_tank_consecutive_na += 1
        if _heating_tank_consecutive_na >= consecutive_required:
            if not _heating_tank_sensor_na_lockout:
                print(
                    f"[CONTROL][SAFETY] Heating tank sensor N/A for {_heating_tank_consecutive_na} consecutive readings - "
                    "locking out heater until sensor is detected again"
                )
            _heating_tank_sensor_na_lockout = True
        else:
            print(
                f"[CONTROL][SAFETY] Heating tank sensor N/A "
                f"[reading {_heating_tank_consecutive_na}/{consecutive_required}] - keeping heater OFF"
            )
        return True
    if _heating_tank_sensor_na_lockout:
        print(f"[CONTROL] Heating tank sensor detected again ({float(heating_tank_temp):.2f}C) - clearing heater N/A lockout")
    _heating_tank_consecutive_na = 0
    _heating_tank_sensor_na_lockout = False
    return False


def _track_main_temp_sensor_na(temperature, consecutive_required: int = TEMP_CONSECUTIVE_REQUIRED) -> bool:
    """
    Track consecutive N/A readings for the main tank sensor without falling back to simulated values.
    Returns True if `temperature` is invalid/N/A (and updates lockout state), False if valid.
    """
    global _main_temp_consecutive_na, _main_temp_sensor_na_lockout
    if _is_invalid_temp_reading(temperature):
        _main_temp_consecutive_na += 1
        if _main_temp_consecutive_na >= consecutive_required:
            if not _main_temp_sensor_na_lockout:
                print(
                    f"[CONTROL][SAFETY] Main tank sensor N/A for {_main_temp_consecutive_na} consecutive readings - "
                    "closing heating and cooling valves (0%) with no simulated fallback"
                )
            _main_temp_sensor_na_lockout = True
        else:
            print(
                f"[CONTROL] Main tank temperature sensor N/A "
                f"[reading {_main_temp_consecutive_na}/{consecutive_required}] - "
                f"waiting for {consecutive_required} consecutive N/A readings before closing heating/cooling valves"
            )
        return True
    if _main_temp_sensor_na_lockout:
        print(f"[CONTROL] Main tank sensor detected again ({float(temperature):.2f}C) - clearing valve N/A lockout")
    _main_temp_consecutive_na = 0
    _main_temp_sensor_na_lockout = False
    return False

MIXING_TANK_TEMP_LIMIT = 1.0  # Limit (C) above setpoint for heating or below setpoint for cooling
_heating_disabled_by_mixing = False
_cooling_disabled_by_mixing = False
_mix_consecutive_heat_disable = 0
_mix_consecutive_heat_enable = 0
_mix_consecutive_cool_disable = 0
_mix_consecutive_cool_enable = 0


def reset_temperature_control_state(preserve_valve_positions: bool = False):
    """Reset consecutive reading counters for temperature threshold debouncing, mixing tank control, startup state, and heating tank pump state."""
    global _temp_consecutive_high, _temp_consecutive_low
    global _heating_tank_consecutive_low, _heating_tank_consecutive_at_or_above
    global _heating_tank_consecutive_optimal, _heating_tank_consecutive_high
    global _heating_tank_consecutive_na, _heating_tank_sensor_na_lockout
    global _main_temp_consecutive_na, _main_temp_sensor_na_lockout
    global _heating_disabled_by_mixing, _cooling_disabled_by_mixing
    global _mix_consecutive_heat_disable, _mix_consecutive_heat_enable
    global _mix_consecutive_cool_disable, _mix_consecutive_cool_enable
    global _heating_tank_adjusting, _heating_tank_setpoint_just_set, _heating_pump_cooldown_active
    global _active_temp_control_mode, _temp_regulation_focus, _last_main_temp_setpoint, _peltiers_always_on
    global startupPhase, _startup_heating_tank_ready, _startup_main_temp_ready, _startup_do_ready
    global heatingValvePosition, heatingValve90Origin, _last_synced_heating_valve_open
    global coolingValvePosition, coolingValve90Origin, _last_synced_cooling_valve_open
    _temp_consecutive_high = 0
    _temp_consecutive_low = 0
    _heating_tank_consecutive_low = 0
    _heating_tank_consecutive_at_or_above = 0
    _heating_tank_consecutive_optimal = 0
    _heating_tank_consecutive_high = 0
    _heating_tank_consecutive_na = 0
    _heating_tank_sensor_na_lockout = False
    _main_temp_consecutive_na = 0
    _main_temp_sensor_na_lockout = False
    _heating_disabled_by_mixing = False
    _cooling_disabled_by_mixing = False
    _mix_consecutive_heat_disable = 0
    _mix_consecutive_heat_enable = 0
    _mix_consecutive_cool_disable = 0
    _mix_consecutive_cool_enable = 0
    _heating_tank_adjusting = False
    _heating_tank_setpoint_just_set = False
    _heating_pump_cooldown_active = False
    _active_temp_control_mode = None
    _temp_regulation_focus = None
    _last_main_temp_setpoint = None
    _peltiers_always_on = False
    startupPhase = STARTUP_PHASE_IDLE
    _startup_heating_tank_ready = False
    _startup_main_temp_ready = False
    _startup_do_ready = False
    if not preserve_valve_positions:
        heatingValvePosition = 100 if heatingValveOpen else 0
        heatingValve90Origin = None
        _last_synced_heating_valve_open = bool(heatingValveOpen)
        coolingValvePosition = 100 if coolingValveOpen else 0
        coolingValve90Origin = None
        _last_synced_cooling_valve_open = bool(coolingValveOpen)
    cancel_pump_timers()


def get_temperature_regulation_focus():
    """Return the current main tank temperature regulation focus ('heating', 'cooling', or None)."""
    return _temp_regulation_focus


def set_main_temp_setpoint(setpoint: float):
    """
    Record a newly configured main tank temperature setpoint from the web app slider.
    Resets `_temp_regulation_focus` and consecutive threshold counters so the new
    adjustment period determines whether regulation is heating-focused or cooling-focused.
    """
    global _last_main_temp_setpoint, _temp_regulation_focus
    global _temp_consecutive_high, _temp_consecutive_low
    try:
        val = round(float(setpoint), 4)
    except (TypeError, ValueError):
        return
    _last_main_temp_setpoint = val
    _temp_regulation_focus = None
    _temp_consecutive_high = 0
    _temp_consecutive_low = 0
    print(f"[CONTROL] Main tank setpoint updated -> {val:.2f}C (regulation focus reset for new adjustment)")


def set_heating_tank_setpoint(setpoint: float):
    """
    Record a newly configured heating tank temperature setpoint from the web app slider.
    Clamps within [HEATING_TANK_MIN_SETPOINT (27C), HEATING_TANK_MAX_SETPOINT (40C)],
    enters the heating tank adjusting phase (enabling the heater up to setpoint - 0.5C
    even if already within the 2.0C threshold), and marks the setpoint as just set so
    that if the heating tank sensor detects that the current heating tank temperature is
    too high (verified over 3 consecutive readings), the heating tank water pump will
    activate until the setpoint is met.
    """
    global heatingTankSetpoint, _heating_tank_adjusting, _heating_tank_setpoint_just_set
    global _heating_tank_consecutive_low, _heating_tank_consecutive_at_or_above
    global _heating_tank_consecutive_optimal, _heating_tank_consecutive_high
    try:
        val = float(setpoint)
    except (TypeError, ValueError):
        return
    heatingTankSetpoint = max(HEATING_TANK_MIN_SETPOINT, min(HEATING_TANK_MAX_SETPOINT, val))
    _heating_tank_consecutive_low = 0
    _heating_tank_consecutive_at_or_above = 0
    _heating_tank_consecutive_optimal = 0
    _heating_tank_consecutive_high = 0
    _heating_tank_adjusting = True
    _heating_tank_setpoint_just_set = True
    print(f"[CONTROL] Heating tank setpoint updated -> {heatingTankSetpoint:.2f}C")


def applyHeatingTankControl(
    heating_tank_temp: float,
    setpoint: float = None,
    tolerance: float = None,
    consecutive_required: int = TEMP_CONSECUTIVE_REQUIRED,
):
    """
    Sensor-based heater and heating tank water pump control:
    - During normal steady-state regulation (post-adjusting):
        Compares the heating tank temperature against (setpoint - 2.0C) to prevent thermal
        overshoot: waits for 3 consecutive readings < setpoint - 2.0C to activate the heater
        relay, and deactivates immediately on the first reading >= setpoint - 2.0C.
    - During the heating tank adjusting phase (initial startup or after setpoint change):
        If the heating tank has not yet reached the setpoint and is within the 2.0C threshold,
        still enables the heater (after 3 consecutive readings if currently OFF, or keeps it
        ON) until the heating tank reaches setpoint - 0.5C, then turns the heater OFF
        immediately and exits the heater adjusting phase.
    - Tracks optimal readiness separately (heating_tank_temp >= setpoint - 1.0C for 3 readings)
      so initial startup continues showing Adjusting until the optimal band is reached.
    - Additional logic for setpoint change:
        When the setpoint has just been set and the heating tank sensor detects that the
        current heating tank temperature is too high (> setpoint) for 3 consecutive readings,
        activates the heating tank water pump until the heating tank temperature drops to <= setpoint.
    """
    global heatingTankSetpoint, _heating_tank_adjusting, _heating_tank_setpoint_just_set, _heating_pump_cooldown_active
    global _heating_tank_consecutive_low, _heating_tank_consecutive_at_or_above
    global _heating_tank_consecutive_optimal, _heating_tank_consecutive_high

    if maintenanceModeActive:
        return

    if setpoint is not None:
        try:
            heatingTankSetpoint = float(setpoint)
        except (TypeError, ValueError):
            pass

    is_adjusting = bool(_heating_tank_adjusting)
    if tolerance is None:
        tolerance = HEATING_TANK_ADJUSTING_TOLERANCE if is_adjusting else HEATING_TANK_TEMP_TOLERANCE

    target = float(heatingTankSetpoint)

    if _track_heating_tank_sensor_na(heating_tank_temp, consecutive_required=consecutive_required):
        # Safety: if heating tank sensor cannot be read or returns 85.0C power-on reset,
        # reset counters, keep heater OFF, and lock out heater after 3 consecutive N/A readings.
        _heating_tank_consecutive_low = 0
        _heating_tank_consecutive_at_or_above = 0
        _heating_tank_consecutive_optimal = 0
        _heating_tank_consecutive_high = 0
        if _heating_tank_sensor_na_lockout and _heating_pump_cooldown_active:
            with _pump_lock:
                _heating_pump_cooldown_active = False
                if (
                    _valve_refill_active != "heating"
                    and not _valve_90_pump_active
                    and not _valve_open_refill_active
                ):
                    heatingPump(False)
        _set_heater_relay(False)
        return

    temp_val = round(float(heating_tank_temp), 4)
    target_rounded = round(target, 4)
    trigger_threshold = round(target - float(tolerance), 4)
    optimal_low_threshold = round(target - float(HEATING_TANK_OPTIMAL_TOLERANCE), 4)

    if temp_val >= optimal_low_threshold:
        _heating_tank_consecutive_optimal += 1
    else:
        _heating_tank_consecutive_optimal = 0

    if temp_val < trigger_threshold:
        _heating_tank_consecutive_low += 1
        _heating_tank_consecutive_at_or_above = 0
        _heating_tank_consecutive_high = 0
        _heating_tank_setpoint_just_set = False
        if _heating_pump_cooldown_active:
            with _pump_lock:
                _heating_pump_cooldown_active = False
                if _valve_refill_active != "heating" and not _valve_90_pump_active and not _valve_open_refill_active:
                    heatingPump(False)
        phase_label = " [adjusting to -0.5C]" if is_adjusting else ""
        if _heating_tank_consecutive_low >= consecutive_required or heaterActive:
            if not heaterActive:
                print(
                    f"[CONTROL] Heating tank temp LOW{phase_label} ({temp_val}C < {trigger_threshold}C, setpoint {target}C) "
                    f"[reading {_heating_tank_consecutive_low}/{consecutive_required}] - activating heater"
                )
            _set_heater_relay(True)
        else:
            print(
                f"[CONTROL] Heating tank temp LOW{phase_label} ({temp_val}C < {trigger_threshold}C, setpoint {target}C) "
                f"[reading {_heating_tank_consecutive_low}/{consecutive_required}] - "
                f"waiting for {consecutive_required} consecutive readings before activating heater"
            )
    else:
        _heating_tank_consecutive_low = 0
        _heating_tank_consecutive_at_or_above += 1
        if is_adjusting:
            _heating_tank_adjusting = False
        if heaterActive:
            print(
                f"[CONTROL] Heating tank temp AT/ABOVE shutoff threshold ({temp_val}C >= {trigger_threshold}C, setpoint {target}C) "
                "- deactivating heater immediately"
            )
        _set_heater_relay(False)

        if _heating_tank_setpoint_just_set:
            if temp_val > target_rounded:
                _heating_tank_consecutive_high += 1
                if _heating_tank_consecutive_high >= consecutive_required:
                    _heating_tank_setpoint_just_set = False
                    _heating_tank_consecutive_high = 0
                    with _pump_lock:
                        _heating_pump_cooldown_active = True
                        heatingPump(True)
                    print(
                        f"[CONTROL] Heating tank temp TOO HIGH after setpoint change ({temp_val}C > {target}C) "
                        f"[reading {consecutive_required}/{consecutive_required}] - "
                        f"activating heating tank water pump until setpoint is met"
                    )
                else:
                    print(
                        f"[CONTROL] Heating tank temp TOO HIGH after setpoint change ({temp_val}C > {target}C) "
                        f"[reading {_heating_tank_consecutive_high}/{consecutive_required}] - "
                        f"waiting for {consecutive_required} consecutive readings before activating heating tank water pump"
                    )
            else:
                _heating_tank_consecutive_high = 0
                _heating_tank_setpoint_just_set = False
                if _heating_pump_cooldown_active:
                    with _pump_lock:
                        _heating_pump_cooldown_active = False
                        if _valve_refill_active != "heating" and not _valve_90_pump_active and not _valve_open_refill_active:
                            heatingPump(False)
                    print(
                        f"[CONTROL] Heating tank setpoint met ({temp_val}C <= {target}C) - deactivating heating tank water pump"
                    )
        elif _heating_pump_cooldown_active:
            _heating_tank_consecutive_high = 0
            if temp_val <= target_rounded:
                with _pump_lock:
                    _heating_pump_cooldown_active = False
                    if _valve_refill_active != "heating" and not _valve_90_pump_active and not _valve_open_refill_active:
                        heatingPump(False)
                print(
                    f"[CONTROL] Heating tank setpoint met ({temp_val}C <= {target}C) - deactivating heating tank water pump"
                )
            else:
                with _pump_lock:
                    if not heatingPumpActive:
                        heatingPump(True)
        else:
            _heating_tank_consecutive_high = 0


def applyTemperatureControl(
    temperature: float,
    setpoint: float,
    tolerance: float = TEMP_TOLERANCE,
    secondary_temp: float = None,
    consecutive_required: int = TEMP_CONSECUTIVE_REQUIRED,
    mixing_temp_limit: float = MIXING_TANK_TEMP_LIMIT,
):
    """
    Maintains main tank water temperature and guarantees continuous water circulation:
    - Main valve: ALWAYS ON for constant circulation.
    - Focus tracking (`_temp_regulation_focus`):
        Determined by the primary temperature regulation triggered during initial adjustment
        or after a main tank setpoint change ("cooling" or "heating").
    - temp >= setpoint + tolerance:
        Waits until 3 consecutive readings show that temperature has reached or exceeded threshold
        before triggering cooling.
        Once triggered:
        Cooling valve FULLY OPEN (100%), heating valve FULLY CLOSED (0%).
        If cooling valve remains open for 50s without meeting setpoint, closes cooling valve (0%),
        runs cooling pump for PUMP_REFILL_DURATION to refill, turns pump off, and reopens cooling valve (100%).
        When cooling-focused (`_temp_regulation_focus == "cooling"`), active cooling stays extended
        until main tank temperature reaches or drops below the actual setpoint (`temp <= setpoint`)
        instead of stopping at `< setpoint + tolerance`, and once stabilized, cooling re-enables
        whenever `temp > setpoint` (for 3 consecutive readings) instead of waiting for
        `temp >= setpoint + tolerance`.
    - temp <= setpoint - tolerance:
        Waits until 3 consecutive readings show that temperature has reached or dropped below threshold
        before triggering heating.
        Once triggered:
        Heating valve FULLY OPEN (100%), cooling valve FULLY CLOSED (0%).
        Heating always deactivates once `temp > setpoint - tolerance` (within +-tolerance), moving
        both valves to 90% closed (10% open). When heating-focused, any cooling triggered at
        `>= setpoint + tolerance` follows the standard tolerance band (deactivating at `< setpoint + tolerance`).
    - temp within tolerance band (stabilized, and not in cooling-focused extended cooling):
        Cancels any 50s valve-open timer.
        Moves BOTH heating and cooling valves simultaneously to 90% closed (10% open for
        constant water flow) once no tank refill is in progress.
    """
    global last_temp_system, _temp_consecutive_high, _temp_consecutive_low
    global _heating_disabled_by_mixing, _cooling_disabled_by_mixing
    global _mix_consecutive_heat_disable, _mix_consecutive_heat_enable
    global _mix_consecutive_cool_disable, _mix_consecutive_cool_enable
    global _active_temp_control_mode, _temp_regulation_focus, _last_main_temp_setpoint

    if maintenanceModeActive:
        return

    # Mixer is always enabled during normal operation
    if not mixerActive:
        mixer(True)

    if _track_main_temp_sensor_na(temperature, consecutive_required=consecutive_required):
        _temp_consecutive_high = 0
        _temp_consecutive_low = 0
        if _main_temp_sensor_na_lockout:
            with _pump_lock:
                _active_temp_control_mode = None
                _stop_valve_cycle(mode=None, stop_refill=True)
                _stop_valve_90_pump_cycle(stop_pumps=True)
                heatingSystem(False)
                coolingSystem(False)
                _heating_disabled_by_mixing = False
                _cooling_disabled_by_mixing = False
                _mix_consecutive_heat_disable = 0
                _mix_consecutive_heat_enable = 0
                _mix_consecutive_cool_disable = 0
                _mix_consecutive_cool_enable = 0
                setHeatingValvePosition(0)
                setCoolingValvePosition(0)
        return

    if setpoint is None:
        return

    temperature = float(temperature)
    temp_rounded = round(temperature, 4)
    setpoint_rounded = round(float(setpoint), 4)
    if _last_main_temp_setpoint is not None and setpoint_rounded != _last_main_temp_setpoint:
        _temp_regulation_focus = None
    _last_main_temp_setpoint = setpoint_rounded

    high = round(setpoint_rounded + tolerance, 4)
    low  = round(setpoint_rounded - tolerance, 4)

    # Resolve secondary temperature if provided
    if secondary_temp is not None and abs(float(secondary_temp) - 85.0) < 0.01:
        secondary_temp = None
    if secondary_temp is None:
        secondary_temp = read_secondary_temp_sensor()
    if secondary_temp is None:
        secondary_temp = round(temperature + random.uniform(-0.5, 0.5), 2)

    # Ensure main valve is always open for constant circulation
    if not mainValveOpen:
        mainValve(True)

    _sync_valve_position_from_legacy_flag("heating")
    _sync_valve_position_from_legacy_flag("cooling")

    cooling_focused = (_temp_regulation_focus == "cooling")
    cooling_threshold_met = (
        temp_rounded > setpoint_rounded
        if cooling_focused
        else temp_rounded >= high
    )
    cooling_extended = (
        cooling_focused
        and _active_temp_control_mode == "cooling"
        and temp_rounded > setpoint_rounded
    )

    if cooling_threshold_met or cooling_extended:
        if cooling_threshold_met:
            _temp_consecutive_high += 1
        _temp_consecutive_low = 0

        # If heating system was actively heating (or refilling heating tank), immediately stop it
        if heatingSystemActive or heatingValvePosition == 100 or _valve_refill_active == "heating":
            _stop_valve_cycle("heating", stop_refill=True)
            heatingSystem(False)
            setHeatingValvePosition(0)
            if _active_temp_control_mode == "heating":
                _active_temp_control_mode = None
            _heating_disabled_by_mixing = False
            _mix_consecutive_heat_disable = 0
            _mix_consecutive_heat_enable = 0

        if (
            _temp_consecutive_high >= consecutive_required
            or coolingSystemActive
            or _cooling_disabled_by_mixing
            or _valve_refill_active == "cooling"
            or cooling_extended
        ):
            with _pump_lock:
                was_at_90 = (heatingValvePosition == 90 or coolingValvePosition == 90)
                run_open_refill = was_at_90 and _valve_refill_active != "cooling"
                _stop_valve_90_pump_cycle(stop_pumps=not run_open_refill)
                last_temp_system = "cooling"
                _active_temp_control_mode = "cooling"
                if _temp_regulation_focus is None:
                    _temp_regulation_focus = "cooling"
                heatingSystem(False)
                setHeatingValvePosition(0)
                _heating_disabled_by_mixing = False
                _mix_consecutive_heat_disable = 0
                _mix_consecutive_heat_enable = 0

                if _valve_refill_active == "cooling":
                    # Cooling tank is currently refilling -> keep cooling valve closed until refill finishes
                    setCoolingValvePosition(0)
                else:
                    setCoolingValvePosition(100)
                    _ensure_valve_open_cycle("cooling", run_pumps_during_open=run_open_refill)
            mainValve(True)

            mix_cool_limit = round(setpoint - mixing_temp_limit, 4)

            if not _cooling_disabled_by_mixing:
                if round(secondary_temp, 4) <= mix_cool_limit:
                    _mix_consecutive_cool_disable += 1
                    _mix_consecutive_cool_enable = 0
                    if _mix_consecutive_cool_disable >= consecutive_required:
                        print(f"[CONTROL] Mixing tank temp LOW ({secondary_temp}C <= {mix_cool_limit}C) [reading {_mix_consecutive_cool_disable}/{consecutive_required}] - disabling cooling system (cooling valve remains OPEN, mixing fan remains ON)")
                        _cooling_disabled_by_mixing = True
                        coolingSystem(False)
                        _mix_consecutive_cool_disable = 0
                    else:
                        print(f"[CONTROL] Mixing tank temp LOW ({secondary_temp}C <= {mix_cool_limit}C) [reading {_mix_consecutive_cool_disable}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings before disabling cooling")
                        coolingSystem(True)
                else:
                    _mix_consecutive_cool_disable = 0
                    coolingSystem(True)
                    if cooling_focused and temp_rounded < high:
                        print(f"[CONTROL] Tank temp COOLING TO SETPOINT ({temperature}C > {setpoint}C, cooling-focused) [reading {_temp_consecutive_high}/{consecutive_required}] - cooling active (cooling valve 100%, heating valve 0%, mixing tank {secondary_temp}C > {mix_cool_limit}C)")
                    else:
                        print(f"[CONTROL] Tank temp HIGH ({temperature}C >= {high}C) [reading {_temp_consecutive_high}/{consecutive_required}] - cooling active (cooling valve 100%, heating valve 0%, mixing tank {secondary_temp}C > {mix_cool_limit}C)")
            else:
                if round(secondary_temp, 4) > mix_cool_limit:
                    _mix_consecutive_cool_enable += 1
                    _mix_consecutive_cool_disable = 0
                    if _mix_consecutive_cool_enable >= consecutive_required:
                        print(f"[CONTROL] Mixing tank temp ABOVE limit ({secondary_temp}C > {mix_cool_limit}C) [reading {_mix_consecutive_cool_enable}/{consecutive_required}] - re-enabling cooling system")
                        _cooling_disabled_by_mixing = False
                        coolingSystem(True)
                        _mix_consecutive_cool_enable = 0
                    else:
                        print(f"[CONTROL] Mixing tank temp ABOVE limit ({secondary_temp}C > {mix_cool_limit}C) [reading {_mix_consecutive_cool_enable}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings before re-enabling cooling")
                        coolingSystem(False)
                else:
                    _mix_consecutive_cool_enable = 0
                    coolingSystem(False)
                    print(f"[CONTROL] Cooling paused by mixing tank under-temp ({secondary_temp}C <= {mix_cool_limit}C) - cooling valve remains OPEN, mixing fan remains ON")
        else:
            if cooling_focused and temp_rounded < high:
                print(f"[CONTROL] Tank temp ABOVE SETPOINT ({temperature}C > {setpoint}C, cooling-focused) [reading {_temp_consecutive_high}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings before triggering cooling")
            else:
                print(f"[CONTROL] Tank temp HIGH ({temperature}C >= {high}C) [reading {_temp_consecutive_high}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings before triggering cooling")
            mainValve(True)

    elif temp_rounded <= low:
        _temp_consecutive_low += 1
        _temp_consecutive_high = 0

        # If cooling system was actively cooling (or refilling cooling tank), immediately stop it
        if coolingSystemActive or coolingValvePosition == 100 or _valve_refill_active == "cooling":
            _stop_valve_cycle("cooling", stop_refill=True)
            coolingSystem(False)
            setCoolingValvePosition(0)
            if _active_temp_control_mode == "cooling":
                _active_temp_control_mode = None
            _cooling_disabled_by_mixing = False
            _mix_consecutive_cool_disable = 0
            _mix_consecutive_cool_enable = 0

        if (
            _temp_consecutive_low >= consecutive_required
            or heatingSystemActive
            or _heating_disabled_by_mixing
            or _valve_refill_active == "heating"
        ):
            with _pump_lock:
                was_at_90 = (heatingValvePosition == 90 or coolingValvePosition == 90)
                run_open_refill = was_at_90 and _valve_refill_active != "heating"
                _stop_valve_90_pump_cycle(stop_pumps=not run_open_refill)
                last_temp_system = "heating"
                _active_temp_control_mode = "heating"
                if _temp_regulation_focus is None:
                    _temp_regulation_focus = "heating"
                coolingSystem(False)
                setCoolingValvePosition(0)
                _cooling_disabled_by_mixing = False
                _mix_consecutive_cool_disable = 0
                _mix_consecutive_cool_enable = 0

                if _valve_refill_active == "heating":
                    # Heating tank is currently refilling -> keep heating valve closed until refill finishes
                    setHeatingValvePosition(0)
                else:
                    setHeatingValvePosition(100)
                    _ensure_valve_open_cycle("heating", run_pumps_during_open=run_open_refill)
            mainValve(True)

            mix_heat_limit = round(setpoint + mixing_temp_limit, 4)

            if not _heating_disabled_by_mixing:
                if round(secondary_temp, 4) >= mix_heat_limit:
                    _mix_consecutive_heat_disable += 1
                    _mix_consecutive_heat_enable = 0
                    if _mix_consecutive_heat_disable >= consecutive_required:
                        print(f"[CONTROL] Mixing tank temp HIGH ({secondary_temp}C >= {mix_heat_limit}C) [reading {_mix_consecutive_heat_disable}/{consecutive_required}] - disabling heating system (heating valve remains OPEN, mixing fan remains ON)")
                        _heating_disabled_by_mixing = True
                        heatingSystem(False)
                        _mix_consecutive_heat_disable = 0
                    else:
                        print(f"[CONTROL] Mixing tank temp HIGH ({secondary_temp}C >= {mix_heat_limit}C) [reading {_mix_consecutive_heat_disable}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings before disabling heating")
                        heatingSystem(True)
                else:
                    _mix_consecutive_heat_disable = 0
                    heatingSystem(True)
                    print(f"[CONTROL] Tank temp LOW ({temperature}C <= {low}C) [reading {_temp_consecutive_low}/{consecutive_required}] - activating heating (heating valve 100%, cooling valve 0%, mixing tank {secondary_temp}C < {mix_heat_limit}C)")
            else:
                if round(secondary_temp, 4) < mix_heat_limit:
                    _mix_consecutive_heat_enable += 1
                    _mix_consecutive_heat_disable = 0
                    if _mix_consecutive_heat_enable >= consecutive_required:
                        print(f"[CONTROL] Mixing tank temp BELOW limit ({secondary_temp}C < {mix_heat_limit}C) [reading {_mix_consecutive_heat_enable}/{consecutive_required}] - re-enabling heating system")
                        _heating_disabled_by_mixing = False
                        heatingSystem(True)
                        _mix_consecutive_heat_enable = 0
                    else:
                        print(f"[CONTROL] Mixing tank temp BELOW limit ({secondary_temp}C < {mix_heat_limit}C) [reading {_mix_consecutive_heat_enable}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings before re-enabling heating")
                        heatingSystem(False)
                else:
                    _mix_consecutive_heat_enable = 0
                    heatingSystem(False)
                    print(f"[CONTROL] Heating paused by mixing tank over-temp ({secondary_temp}C >= {mix_heat_limit}C) - heating valve remains OPEN, mixing fan remains ON")
        else:
            print(f"[CONTROL] Tank temp LOW ({temperature}C <= {low}C) [reading {_temp_consecutive_low}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings before triggering heating")
            mainValve(True)

    else:
        _temp_consecutive_high = 0
        _temp_consecutive_low = 0
        _heating_disabled_by_mixing = False
        _cooling_disabled_by_mixing = False
        _mix_consecutive_heat_disable = 0
        _mix_consecutive_heat_enable = 0
        _mix_consecutive_cool_disable = 0
        _mix_consecutive_cool_enable = 0
        _active_temp_control_mode = "stable"
        print(f"[CONTROL] Main Tank temp STABLE ({temperature}C within +-{tolerance}C of setpoint {setpoint}C)")
        coolingSystem(False)
        heatingSystem(False)
        mainValve(True)

        with _pump_lock:
            if _valve_refill_active is None:
                was_fully_open = (heatingValvePosition == 100 or coolingValvePosition == 100)
                _cancel_valve_open_timer(stop_pumps=not was_fully_open)
                # Simultaneously set both heating and cooling valves to 90% closed for constant small water flow
                setHeatingValvePosition(90)
                setCoolingValvePosition(90)
                if was_fully_open:
                    _start_valve_90_pump_run(
                        reason="Valves moved from fully open (100%) to 90% closed"
                    )
                else:
                    _ensure_valve_90_pump_cycle()
                print("[CONTROL] Circulation: Main tank stable -> both heating and cooling valves set to 90% closed")
            else:
                _cancel_valve_open_timer()
                print(
                    f"[CONTROL] Main tank stable while {_valve_refill_active} tank refill is in progress - "
                    "will move both valves to 90% closed when refill finishes"
                )


# ---------------------------------------------------------------------------
# Initial Startup & Full Adjustment Phase Orchestration
# ---------------------------------------------------------------------------

def is_startup_adjusting() -> bool:
    """Return True while the initial startup full adjustment phase is still in progress."""
    return startupPhase in (
        STARTUP_PHASE_HEATING_TANK_ADJUST,
        STARTUP_PHASE_MAIN_ADJUST,
    )


def get_startup_state() -> dict:
    """Return current startup phase and per-parameter readiness flags."""
    return {
        "phase": startupPhase,
        "heating_tank_ready": bool(_startup_heating_tank_ready),
        "heating_tank_adjusting": bool(_heating_tank_adjusting),
        "main_temp_ready": bool(_startup_main_temp_ready),
        "do_ready": bool(_startup_do_ready),
        "peltiers_always_on": bool(_peltiers_always_on),
    }


def begin_initial_startup(app=None):
    """
    Start the main program initial startup sequence after exiting initial maintenance mode:
    1. Ensure both heating and cooling pumps are OFF (no automatic startup tank refill —
       users confirm tanks are manually refilled during initial maintenance mode).
    2. Close both heating and cooling valves (0%) so neither opens before heating tank reaches setpoint.
    3. Keep mixer enabled, activate cooling system (all 8 peltiers, always ON), and enter
       STARTUP_PHASE_HEATING_TANK_ADJUST so sensor-based heating tank control brings the
       heating tank to the user setpoint FIRST before either heating or cooling valve opens
       (even if the main tank requires cooling).
    4. Once heating tank, main tank temperature, and dissolved oxygen are all fully adjusted,
       transition to normal automated operation (STARTUP_PHASE_RUNNING).
    """
    global startupPhase, _startup_heating_tank_ready, _startup_main_temp_ready, _startup_do_ready
    global _peltiers_always_on, heatingTankSetpoint, _heating_tank_adjusting

    def _load_setpoint():
        global heatingTankSetpoint
        try:
            from app.models import get_control_settings
            settings = get_control_settings()
            if "heating_tank_setpoint" in settings and settings["heating_tank_setpoint"] is not None:
                heatingTankSetpoint = float(settings["heating_tank_setpoint"])
        except Exception:
            pass

    if app is not None:
        try:
            with app.app_context():
                _load_setpoint()
        except Exception:
            pass
    else:
        _load_setpoint()

    with _pump_lock:
        reset_temperature_control_state(preserve_valve_positions=True)
        _heating_tank_adjusting = True
        # Keep cooling system (all 8 peltiers, always ON) continuously enabled without toggling OFF
        _peltiers_always_on = True
        _set_heater_relay(False)
        heatingSystem(False)
        coolingSystem(False)
        heatingPump(False)
        coolingPump(False)

        # Ensure mixer is always enabled during normal operation
        if not mixerActive:
            mixer(True)

        # Ensure both heating and cooling valves are fully closed during heating tank warmup
        setHeatingValvePosition(0)
        setCoolingValvePosition(0)

        # Ensure all 8 cooling peltiers are ON
        _set_peltiers_relay(True)

        startupPhase = STARTUP_PHASE_HEATING_TANK_ADJUST
        _startup_heating_tank_ready = False
        _startup_main_temp_ready = False
        _startup_do_ready = False

        try:
            import app.api.routes as api_routes
            api_routes.reset_adjusting_state_for_startup()
        except Exception:
            pass

        print(
            "[STARTUP] Initial startup begun (no automatic startup tank refill) - "
            "heating & cooling valves closed (0%), pumps OFF, "
            "cooling system (8 peltiers) activated (always ON), heating tank sensor control activated. "
            "Waiting for heating tank to reach user setpoint before opening heating/cooling valves."
        )


def run_automated_control_cycle(
    temperature: float,
    temp_setpoint: float,
    secondary_temp: float,
    heating_tank_temp: float,
    heating_tank_setpoint: float,
    do_level: float,
    do_setpoint: float,
):
    """
    Unified control tick called by the main sensor loop:
    - During STARTUP_PHASE_HEATING_TANK_ADJUST: keeps cooling system (peltiers) ON and runs 3-reading
      heating tank sensor control + DO adjustment while keeping BOTH heating and cooling valves CLOSED (0%)
      until the heating tank reaches the user setpoint (3 consecutive readings >= setpoint - 1.0C).
    - During STARTUP_PHASE_MAIN_ADJUST: heating tank is ready -> adjusts main tank temperature (with 50s/refill
      valve-pump refill cycles and 90%-closed stabilization) and DO while maintaining the heating tank,
      until all parameters have fully reached their setpoints.
    - During STARTUP_PHASE_RUNNING (or IDLE): runs full automated parameter control.
    """
    global startupPhase, _startup_heating_tank_ready, _startup_main_temp_ready, _startup_do_ready
    global _heating_tank_adjusting

    if maintenanceModeActive:
        return

    # Ensure mixer remains always enabled throughout normal operation
    if not mixerActive:
        mixer(True)

    if startupPhase == STARTUP_PHASE_HEATING_TANK_ADJUST:
        # Ensure cooling system (peltiers) stays always activated
        if not peltiersActive:
            _set_peltiers_relay(True)

        # If at initial startup the heating tank temperature is already greater than the
        # setpoint (and no user-lowered setpoint cooldown is pending), skip the heating tank
        # adjusting phase immediately and continue with normal execution.
        if (
            not _is_invalid_temp_reading(heating_tank_temp)
            and heating_tank_setpoint is not None
            and not _heating_tank_setpoint_just_set
            and not _heating_pump_cooldown_active
            and round(float(heating_tank_temp), 4) > round(float(heating_tank_setpoint), 4)
        ):
            _heating_tank_adjusting = False
            _startup_heating_tank_ready = True
            startupPhase = STARTUP_PHASE_MAIN_ADJUST
            print(
                f"[STARTUP] Heating tank temp ({heating_tank_temp}C) is already above setpoint "
                f"({heating_tank_setpoint}C) at startup - skipping heating tank adjusting phase "
                "and continuing normal execution"
            )
        else:
            # Keep valves CLOSED until heating tank finishes adjusting
            setHeatingValvePosition(0)
            setCoolingValvePosition(0)

            _track_main_temp_sensor_na(temperature)
            applyHeatingTankControl(heating_tank_temp, heating_tank_setpoint)

            # Allow DO adjustment in parallel while waiting for heating tank to reach setpoint
            if do_level is not None and do_setpoint is not None:
                applyDissolvedOxygenControl(do_level, do_setpoint)
                if abs(round(float(do_level) - float(do_setpoint), 4)) <= DO_TOLERANCE:
                    _startup_do_ready = True

            # Heating tank is considered adjusted once 3 consecutive readings reach the optimal range (>= setpoint - 1.0C)
            # and the heating tank adjusting phase (heating up to >= setpoint - 0.5C) has completed.
            if (
                not _is_invalid_temp_reading(heating_tank_temp)
                and _heating_tank_consecutive_optimal >= TEMP_CONSECUTIVE_REQUIRED
                and not _heating_tank_adjusting
                and not _heating_pump_cooldown_active
            ):
                _startup_heating_tank_ready = True
                startupPhase = STARTUP_PHASE_MAIN_ADJUST
                print(
                    f"[STARTUP] Heating tank reached optimal range ({heating_tank_temp}C near setpoint {heating_tank_setpoint}C "
                    f"for {TEMP_CONSECUTIVE_REQUIRED} consecutive readings) - heating/cooling valves now permitted to adjust main tank"
                )
            return

    if startupPhase == STARTUP_PHASE_MAIN_ADJUST:
        if _peltiers_always_on and not peltiersActive:
            _set_peltiers_relay(True)

        applyHeatingTankControl(heating_tank_temp, heating_tank_setpoint)
        applyTemperatureControl(temperature, temp_setpoint, secondary_temp=secondary_temp)
        if do_level is not None and do_setpoint is not None:
            applyDissolvedOxygenControl(do_level, do_setpoint)

        # Check main tank temperature stabilization
        if not _is_invalid_temp_reading(temperature) and temp_setpoint is not None:
            temp_val = round(float(temperature), 4)
            sp_val = round(float(temp_setpoint), 4)
            high = round(sp_val + TEMP_TOLERANCE, 4)
            low = round(sp_val - TEMP_TOLERANCE, 4)
            upper_ok = (temp_val <= sp_val) if _temp_regulation_focus == "cooling" else (temp_val < high)
            if low < temp_val and upper_ok and _active_temp_control_mode != "cooling":
                _startup_main_temp_ready = True

        # Check dissolved oxygen stabilization
        if do_level is not None and do_setpoint is not None:
            if abs(round(float(do_level) - float(do_setpoint), 4)) <= DO_TOLERANCE:
                _startup_do_ready = True

        if _startup_heating_tank_ready and _startup_main_temp_ready and _startup_do_ready:
            startupPhase = STARTUP_PHASE_RUNNING
            print("[STARTUP] All parameters fully adjusted - entering normal automated control mode")
        return

    # Normal automated operation (STARTUP_PHASE_RUNNING or STARTUP_PHASE_IDLE)
    if _peltiers_always_on and not peltiersActive:
        _set_peltiers_relay(True)
    if temp_setpoint is not None or _is_invalid_temp_reading(temperature):
        applyTemperatureControl(temperature, temp_setpoint, secondary_temp=secondary_temp)
    applyHeatingTankControl(heating_tank_temp, heating_tank_setpoint)
    if do_level is not None and do_setpoint is not None:
        applyDissolvedOxygenControl(do_level, do_setpoint)


def applyDissolvedOxygenControl(do_level: float, setpoint: float, tolerance: float = DO_TOLERANCE):
    """
    Maintains dissolved oxygen level:
    - do_level <= setpoint - tolerance (deviation >= 0.3 mg/L below setpoint):
        DO control enabled -> opens aerator solenoid valve (increments open valve count),
        closes bleed valve by 50%.
    - setpoint - tolerance < do_level < setpoint:
        DO recovering -> maintains current number of open valves.
    - setpoint <= do_level <= setpoint + tolerance (between setpoint and 0.3 mg/L deviation above setpoint):
        DO at/above setpoint -> closes ALL DO aerator valves instead of maintaining current open valves,
        and fully opens bleed valve (100.0%) in response to all solenoid valves closing.
    - do_level > setpoint + tolerance (deviation > 0.3 mg/L above setpoint):
        DO HIGH -> all aerator valves closed, bleed valve fully opened (100.0%) to bleed excess oxygen.
    """
    global _last_do_trig_time

    if maintenanceModeActive:
        return

    if do_level is None or setpoint is None:
        return

    high = round(setpoint + tolerance, 4)
    low  = round(setpoint - tolerance, 4)

    # Upper band: between setpoint and 0.3 mg/L deviation above setpoint
    if setpoint <= do_level <= high:
        print(f"[CONTROL] DO within setpoint to +{tolerance} mg/L ({do_level} mg/L in [{setpoint}, {high}] mg/L) - CLOSING ALL AERATOR VALVES & FULLY OPENING BLEED VALVE")
        if _dosvcounter > 0:
            setDoSolenoidValveCount(0)
        doBleedValve(100.0)
        _last_do_trig_time = 0.0  # Reset trigger timer so re-enabling can respond promptly if needed
        return

    # High DO: exceeding setpoint + tolerance
    if do_level > high:
        if _dosvcounter > 0:
            print(f"[CONTROL] DO HIGH ({do_level} mg/L > {high} mg/L) - closing all aerator valves & fully opening bleed valve")
            setDoSolenoidValveCount(0)
        doBleedValve(100.0)
        return

    # Stable / recovering: between (setpoint - tolerance) and setpoint
    if low < do_level < setpoint:
        print(f"[CONTROL] DO RECOVERING ({do_level} mg/L within -{tolerance} mg/L of setpoint {setpoint} mg/L) - maintaining {_dosvcounter}/{DO_SOLENOID_VALVE_COUNT} open valves, bleed valve {doBleedValvePercent:.1f}%")
        return

    # Low DO: deviation has reached or exceeded 0.3 mg/L below setpoint
    now = time.monotonic()
    if now - _last_do_trig_time < DO_TRIG_INTERVAL:
        return
    _last_do_trig_time = now

    print(f"[CONTROL] DO LOW ({do_level} mg/L <= {low} mg/L, setpoint {setpoint} mg/L) - enabling DO control: opening aerator solenoid, closing bleed 50%")
    doSolenoidValve(True)
    doBleedValve(max(0.0, doBleedValvePercent - 50.0))


# ---------------------------------------------------------------------------
# DS18B20 temperature sensor (1-Wire, RPi only)
# ---------------------------------------------------------------------------

_temp_device_file = None
_temp_secondary_device_file = None
_temp_heating_device_file = None

if isRpiPresent:
    import os as _os
    import glob as _glob

    _os.system("modprobe w1-gpio")
    _os.system("modprobe w1-therm")

    _base_dir = "/sys/bus/w1/devices/"
    _main_id = "28-000000b197bd"
    _mixing_id = "28-000000b260f4"
    _heating_id = _os.environ.get("HEATING_TANK_DEVICE_ID", "").strip() or "28-0623c3671909"

    _temp_device_file = _base_dir + _main_id + "/w1_slave"
    _temp_secondary_device_file = _base_dir + _mixing_id + "/w1_slave"
    if _os.path.exists(_temp_device_file):
        print(f"[RPI] DS18B20 Main tank sensor found: {_temp_device_file}")
    else:
        _temp_device_file = None
        print("[RPI] DS18B20 Main tank sensor not found - Main tank temperature will report N/A (no simulated fallback)")

    if _os.path.exists(_temp_secondary_device_file):
        print(f"[RPI] DS18B20 Mixing sensor found: {_temp_secondary_device_file}")
    else:
        _temp_secondary_device_file = None
        print("[RPI] DS18B20 Mixing sensor not found - Mixing temperature will report N/A")

    if _heating_id and _os.path.exists(_base_dir + _heating_id + "/w1_slave"):
        _temp_heating_device_file = _base_dir + _heating_id + "/w1_slave"
    else:
        _discovered = sorted(_glob.glob(_base_dir + "28-*"))
        _extra = [
            d + "/w1_slave"
            for d in _discovered
            if _os.path.basename(d) not in (_main_id, _mixing_id)
            and _os.path.exists(d + "/w1_slave")
        ]
        if _extra:
            _temp_heating_device_file = _extra[0]

    if _temp_heating_device_file is not None:
        print(f"[RPI] DS18B20 Heating tank sensor found: {_temp_heating_device_file}")
    else:
        print("[RPI] DS18B20 Heating tank sensor not found - Heating tank temperature will report N/A (heater safety lockout will prevent unmonitored operation)")


def _read_temp_raw():
    with open(_temp_device_file, "r") as f:
        return f.readlines()


def _parse_ds18b20(device_file: str, label: str):
    """
    Shared DS18B20 read-and-parse logic.
    Handles CRC checks and filters out the 85.0°C power-on reset artifact (unconverted scratchpad value)
    by waiting for conversion (0.8s) and retrying up to 5 times. Rejects persistent 85.0°C readings.
    """
    import time as _time
    for attempt in range(5):
        try:
            with open(device_file, "r") as f:
                lines = f.readlines()
        except Exception:
            _time.sleep(0.2)
            continue

        retries = 0
        while (not lines or len(lines) < 2 or lines[0].strip()[-3:] != "YES") and retries < 5:
            _time.sleep(0.2)
            try:
                with open(device_file, "r") as f:
                    lines = f.readlines()
            except Exception:
                pass
            retries += 1

        if not lines or len(lines) < 2 or lines[0].strip()[-3:] != "YES":
            _time.sleep(0.2)
            continue

        equals_pos = lines[1].find("t=")
        if equals_pos == -1:
            print(f"[RPI] {label} DS18B20 parse error - reporting N/A")
            return None

        try:
            temp_c = float(lines[1][equals_pos + 2:].strip()) / 1000.0
        except (ValueError, IndexError):
            _time.sleep(0.2)
            continue

        # Check for DS18B20 power-on reset value (85.0°C)
        if abs(temp_c - 85.0) < 0.01:
            print(f"[RPI] {label} DS18B20 returned 85.0C (power-on reset value), waiting for conversion (attempt {attempt + 1}/5)...")
            _time.sleep(0.8)
            continue

        print(f"[RPI] {label} DS18B20 reading: {temp_c:.2f}C")
        return round(temp_c, 2)

    print(f"[RPI] {label} DS18B20 returned persistent invalid 85.0C or failed read - ignoring invalid reading")
    return None


def _refresh_ds18b20_device_file(role: str):
    """Re-check Linux 1-Wire sysfs path on RPi if a DS18B20 sensor was not present at startup."""
    global _temp_device_file, _temp_secondary_device_file, _temp_heating_device_file
    if not isRpiPresent:
        return None
    import os as _os
    import glob as _glob
    base_dir = "/sys/bus/w1/devices/"
    main_id = "28-000000b197bd"
    mixing_id = "28-000000b260f4"
    heating_id = _os.environ.get("HEATING_TANK_DEVICE_ID", "").strip() or "28-0623c3671909"
    if role == "main":
        path = base_dir + main_id + "/w1_slave"
        if _os.path.exists(path):
            _temp_device_file = path
        return _temp_device_file
    if role == "secondary":
        path = base_dir + mixing_id + "/w1_slave"
        if _os.path.exists(path):
            _temp_secondary_device_file = path
        return _temp_secondary_device_file
    if role == "heating":
        path = base_dir + heating_id + "/w1_slave"
        if heating_id and _os.path.exists(path):
            _temp_heating_device_file = path
            return _temp_heating_device_file
        discovered = sorted(_glob.glob(base_dir + "28-*"))
        extra = [
            d + "/w1_slave"
            for d in discovered
            if _os.path.basename(d) not in (main_id, mixing_id)
            and _os.path.exists(d + "/w1_slave")
        ]
        if extra:
            _temp_heating_device_file = extra[0]
        return _temp_heating_device_file
    return None


def read_temp_sensor():
    """
    Read temperature (C) from the DS18B20 1-Wire sensor.
    Returns a float on RPi when the sensor is present and valid,
    or None otherwise. Rejects invalid 85.0C reading.
    """
    if not isRpiPresent:
        print("[DUMMY] Main Tank temperature sensor read - using simulated value")
        return None
    device_file = _temp_device_file or _refresh_ds18b20_device_file("main")
    if device_file is None:
        print("[RPI] Main Tank DS18B20 sensor not detected")
        return None
    try:
        val = _parse_ds18b20(device_file, "primary")
        if val is not None and abs(val - 85.0) < 0.01:
            print("[RPI] Main Tank DS18B20 rejected invalid 85.0C reading")
            return None
        return val
    except Exception as e:
        print(f"[RPI] Main Tank DS18B20 read failed ({e})")
        return None


def read_secondary_temp_sensor():
    """
    Read temperature (C) from the Mixing tank DS18B20 1-Wire sensor.
    Returns a float on RPi when the sensor is present and valid,
    or None otherwise. Rejects invalid 85.0C reading.
    """
    if not isRpiPresent:
        print("[DUMMY] Mixing tank temperature sensor read - using simulated value")
        return None
    device_file = _temp_secondary_device_file or _refresh_ds18b20_device_file("secondary")
    if device_file is None:
        print("[RPI] Mixing tank DS18B20 sensor not detected")
        return None
    try:
        val = _parse_ds18b20(device_file, "secondary")
        if val is not None and abs(val - 85.0) < 0.01:
            print("[RPI] Mixing tank DS18B20 rejected invalid 85.0C reading")
            return None
        return val
    except Exception as e:
        print(f"[RPI] Mixing tank DS18B20 read failed ({e})")
        return None


def read_heating_tank_temp_sensor():
    """
    Read temperature (C) from the Heating tank DS18B20 1-Wire sensor.
    Returns a float on RPi when the sensor is present and valid,
    or None otherwise. Rejects invalid 85.0C reading.
    """
    if not isRpiPresent:
        print("[DUMMY] Heating tank temperature sensor read - using simulated value")
        return None
    device_file = _temp_heating_device_file or _refresh_ds18b20_device_file("heating")
    if device_file is None:
        print("[RPI] Heating tank DS18B20 sensor not detected")
        return None
    try:
        val = _parse_ds18b20(device_file, "heating_tank")
        if val is not None and abs(val - 85.0) < 0.01:
            print("[RPI] Heating tank DS18B20 rejected invalid 85.0C reading")
            return None
        return val
    except Exception as e:
        print(f"[RPI] Heating tank DS18B20 read failed ({e})")
        return None


# ---------------------------------------------------------------------------
# Maintenance Mode (Isolated Manual Component Testing & State Reversion)
# ---------------------------------------------------------------------------

maintenanceModeActive: bool = False
_startup_maintenance_pending: bool = False
_startup_app_ref = None
_system_startup_initialized: bool = False
_maintenance_lock = threading.RLock()
_maintenance_snapshot = None
_maintenance_valve_origins = {
    "heating_valve": None,
    "cooling_valve": None,
}
_maintenance_components = {
    "heater": False,
    "heating_valve": 0,
    "cooling_valve": 100,
    "peltiers": False,
    "aerator_valve_1": False,
    "aerator_valve_2": False,
    "bleed_valve": 0,
    "heating_pump": False,
    "cooling_pump": False,
    "mixing_fan": False,
}


def _nearest_bleed_valve_level(percent: float) -> int:
    """Map a percentage (0..100) to the nearest index in BLEED_VALVE_POSITIONS."""
    clamped = max(0.0, min(100.0, float(percent)))
    return min(
        range(len(BLEED_VALVE_POSITIONS)),
        key=lambda i: abs(BLEED_VALVE_POSITIONS[i] - clamped),
    )


def _validate_bleed_valve_opening(value) -> tuple[int, int]:
    """
    Validate a discrete bleed valve opening (0, 50, or 100).
    Returns (level_index, opening_int). Raises ValueError for invalid values.
    """
    if isinstance(value, bool):
        raise ValueError("Bleed valve opening must be one of 0, 50, 100")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Bleed valve opening must be one of 0, 50, 100") from exc

    for idx, pos in enumerate(BLEED_VALVE_POSITIONS):
        if abs(numeric - pos) < 1e-6:
            return idx, int(round(pos))
    raise ValueError("Bleed valve opening must be one of 0, 50, 100")


def _step_bleed_valve_motor(direction, total_steps: int):
    """Step the bleed valve stepper motor driver by total_steps in the given direction, then disable it."""
    global bleedValveDriverEnabled
    if not (isRpiPresent and GPIO is not None):
        return
    with _valve_motor_lock:
        try:
            GPIO.output(bleedValveEnablePin, GPIO.LOW)
            bleedValveDriverEnabled = True
            GPIO.output(bleedValveDirPin, direction)
            time.sleep(0.005)
            for _ in range(total_steps):
                GPIO.output(bleedValveStepPin, GPIO.HIGH)
                time.sleep(STEP_DELAY)
                GPIO.output(bleedValveStepPin, GPIO.LOW)
                time.sleep(STEP_DELAY)
        except Exception as e:
            logging.error(f"[RPI] GPIO failure during maintenance bleed valve movement: {e}")
            print(f"[RPI] GPIO failure during maintenance bleed valve movement: {e}")
        finally:
            try:
                GPIO.output(bleedValveEnablePin, GPIO.HIGH)
            except Exception as e:
                logging.error(f"[RPI] Failed to disable bleed valve motor driver: {e}")
            bleedValveDriverEnabled = False


def is_maintenance_mode() -> bool:
    """Return True if the system is currently in isolated manual maintenance mode."""
    return bool(maintenanceModeActive)


def is_startup_maintenance_pending() -> bool:
    """Return True if the system is still waiting to exit initial startup maintenance mode."""
    return bool(maintenanceModeActive and _startup_maintenance_pending)


def get_thermal_indicator_state() -> dict:
    """Return current live ON/OFF status for the heater and peltier coolers."""
    with _maintenance_lock:
        if maintenanceModeActive:
            return {
                "heater_on": bool(_maintenance_components.get("heater", False)),
                "cooler_on": bool(_maintenance_components.get("peltiers", False)),
            }
        return {
            "heater_on": bool(heaterActive),
            "cooler_on": bool(peltiersActive or coolingSystemActive),
        }


def begin_startup_maintenance_mode(app=None) -> dict:
    """
    Place the system in initial maintenance mode on boot so the maintenance modal is
    displayed first, with both aerator solenoid valves closed by default and all 8
    cooling peltiers turned ON by default, allowing the user to ensure the water tanks
    are refilled before returning to normal mode.
    Normal startup operation (heating tank warmup, automated control, always-on mixer)
    begins once the user presses 'Return to Normal Mode' (exit_maintenance_mode).
    """
    global _startup_maintenance_pending, _startup_app_ref
    with _maintenance_lock:
        if app is not None:
            _startup_app_ref = app
        # By default during initial launch in maintenance mode, both aerator valves are closed
        # and all 8 cooling peltiers are turned ON.
        setDoSolenoidValveCount(0)
        _set_peltiers_relay(True)
        _startup_maintenance_pending = True
        return enter_maintenance_mode()


def initialize_system_for_startup(app=None) -> dict:
    """
    Idempotently initialize hardware motor/LED states and enter initial startup
    maintenance mode when the main system starts.
    """
    global _system_startup_initialized
    with _maintenance_lock:
        if _system_startup_initialized:
            return get_maintenance_state()
        initializeBleedValveMotor(app)
        initializeValveMotorStates(app)
        initializeLed(app)
        mainValve(True)
        state = begin_startup_maintenance_mode(app)
        _system_startup_initialized = True
        return state


def _current_normal_component_states() -> dict:
    """Read the current normal-mode hardware states for all maintenance-controllable components."""
    _sync_valve_position_from_legacy_flag("heating")
    _sync_valve_position_from_legacy_flag("cooling")
    bleed_level = _nearest_bleed_valve_level(doBleedValvePercent)
    return {
        "heater": bool(heaterActive),
        "heating_valve": int(heatingValvePosition),
        "cooling_valve": int(coolingValvePosition),
        "peltiers": bool(peltiersActive or coolingSystemActive),
        "aerator_valve_1": bool(_dosvcounter >= 1),
        "aerator_valve_2": bool(_dosvcounter >= 2),
        "bleed_valve": int(round(BLEED_VALVE_POSITIONS[bleed_level])),
        "heating_pump": bool(heatingPumpActive),
        "cooling_pump": bool(coolingPumpActive),
        "mixing_fan": bool(mixerActive),
    }


def get_maintenance_state() -> dict:
    """
    Return the current maintenance mode status and component states.
    When maintenance mode is active, returns the isolated maintenance component states;
    when inactive, returns the live normal-mode component states.
    """
    with _maintenance_lock:
        components = (
            dict(_maintenance_components)
            if maintenanceModeActive
            else _current_normal_component_states()
        )
        return {
            "active": bool(maintenanceModeActive),
            "startup_maintenance": bool(maintenanceModeActive and _startup_maintenance_pending),
            "components": components,
        }


def _apply_maintenance_heater(active: bool):
    state = bool(active)
    _maintenance_components["heater"] = state
    if isRpiPresent and GPIO is not None:
        GPIO.output(heatingSystemPin, GPIO.HIGH if state else GPIO.LOW)
        print(f"[MAINTENANCE][RPI] heater relay (GPIO {heatingSystemPin}) -> {'ON' if state else 'OFF'}")
    else:
        print(f"[MAINTENANCE][DUMMY] heater relay -> {'ON' if state else 'OFF'}")


def _apply_maintenance_heating_valve(target_percent):
    target_pos = _validate_water_valve_position(target_percent)
    current_pos = int(_maintenance_components.get("heating_valve", 0))
    origin_90 = _maintenance_valve_origins.get("heating_valve")
    moves, new_origin = _compute_water_valve_moves("heating", current_pos, target_pos, origin_90)
    if not moves:
        _maintenance_components["heating_valve"] = target_pos
        return
    for idx, (from_pos, to_pos, direction, steps) in enumerate(moves):
        action_str = f"OPEN (dir={HEAT_VALVE_OPEN_DIR})" if direction == HEAT_VALVE_OPEN_DIR else f"CLOSE (dir={HEAT_VALVE_CLOSE_DIR})"
        if isRpiPresent and GPIO is not None:
            print(
                f"[MAINTENANCE][RPI] heating valve stepper -> {action_str} {steps} steps "
                f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
            )
            _step_valve_motor(heatValveEnablePin, heatValveDirPin, heatValvePulPin, direction, steps)
        else:
            print(
                f"[MAINTENANCE][DUMMY] heating valve stepper -> {action_str} {steps} steps "
                f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
            )
        _maintenance_components["heating_valve"] = to_pos
        _maintenance_valve_origins["heating_valve"] = new_origin if to_pos == target_pos else None
        if idx < len(moves) - 1 and isRpiPresent and GPIO is not None and VALVE_MULTI_STAGE_DELAY > 0:
            time.sleep(VALVE_MULTI_STAGE_DELAY)
    try:
        from app.models import save_motor_state
        save_motor_state("heating_valve", _encode_water_valve_db_state(target_pos, new_origin))
    except Exception:
        pass


def _apply_maintenance_cooling_valve(target_percent):
    target_pos = _validate_water_valve_position(target_percent)
    current_pos = int(_maintenance_components.get("cooling_valve", 100))
    origin_90 = _maintenance_valve_origins.get("cooling_valve")
    moves, new_origin = _compute_water_valve_moves("cooling", current_pos, target_pos, origin_90)
    if not moves:
        _maintenance_components["cooling_valve"] = target_pos
        return
    for idx, (from_pos, to_pos, direction, steps) in enumerate(moves):
        action_str = f"OPEN (dir={COOL_VALVE_OPEN_DIR})" if direction == COOL_VALVE_OPEN_DIR else f"CLOSE (dir={COOL_VALVE_CLOSE_DIR})"
        if isRpiPresent and GPIO is not None:
            print(
                f"[MAINTENANCE][RPI] cooling valve stepper -> {action_str} {steps} steps "
                f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
            )
            _step_valve_motor(coolValveEnablePin, coolValveDirPin, coolValvePulPin, direction, steps)
        else:
            print(
                f"[MAINTENANCE][DUMMY] cooling valve stepper -> {action_str} {steps} steps "
                f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
            )
        _maintenance_components["cooling_valve"] = to_pos
        _maintenance_valve_origins["cooling_valve"] = new_origin if to_pos == target_pos else None
        if idx < len(moves) - 1 and isRpiPresent and GPIO is not None and VALVE_MULTI_STAGE_DELAY > 0:
            time.sleep(VALVE_MULTI_STAGE_DELAY)
    try:
        from app.models import save_motor_state
        save_motor_state("cooling_valve", _encode_water_valve_db_state(target_pos, new_origin))
    except Exception:
        pass


def _apply_maintenance_peltiers(active: bool):
    state = bool(active)
    _maintenance_components["peltiers"] = state
    if isRpiPresent and GPIO is not None:
        for pin in PELTIER_PINS:
            GPIO.output(pin, GPIO.LOW if state else GPIO.HIGH)
        print(f"[MAINTENANCE][RPI] peltier modules (all {len(PELTIER_PINS)}) -> {'ON' if state else 'OFF'}")
    else:
        print(f"[MAINTENANCE][DUMMY] peltier modules (all {len(PELTIER_PINS)}) -> {'ON' if state else 'OFF'}")


def _apply_maintenance_aerator_valve(valve_num: int, is_open: bool):
    state = bool(is_open)
    if valve_num == 1:
        _maintenance_components["aerator_valve_1"] = state
        pin = doSolenoidValve1
    elif valve_num == 2:
        _maintenance_components["aerator_valve_2"] = state
        pin = doSolenoidValve2
    else:
        raise ValueError(f"Invalid aerator valve number: {valve_num}")
    if isRpiPresent and GPIO is not None:
        GPIO.output(pin, GPIO.LOW if state else GPIO.HIGH)
        print(f"[MAINTENANCE][RPI] aerator solenoid valve {valve_num} (GPIO {pin}) -> {'OPEN' if state else 'CLOSED'}")
    else:
        print(f"[MAINTENANCE][DUMMY] aerator solenoid valve {valve_num} -> {'OPEN' if state else 'CLOSED'}")


def _apply_maintenance_heating_pump(active: bool):
    state = bool(active)
    _maintenance_components["heating_pump"] = state
    if isRpiPresent and GPIO is not None:
        GPIO.output(heatingPumpPin, GPIO.LOW if state else GPIO.HIGH)
        print(f"[MAINTENANCE][RPI] heating tank water pump (GPIO {heatingPumpPin}) -> {'ON' if state else 'OFF'}")
    else:
        print(f"[MAINTENANCE][DUMMY] heating tank water pump -> {'ON' if state else 'OFF'}")


def _apply_maintenance_cooling_pump(active: bool):
    state = bool(active)
    _maintenance_components["cooling_pump"] = state
    if isRpiPresent and GPIO is not None:
        GPIO.output(coolingPumpPin, GPIO.LOW if state else GPIO.HIGH)
        print(f"[MAINTENANCE][RPI] cooling tank water pump (GPIO {coolingPumpPin}) -> {'ON' if state else 'OFF'}")
    else:
        print(f"[MAINTENANCE][DUMMY] cooling tank water pump -> {'ON' if state else 'OFF'}")


def _apply_maintenance_mixing_fan(active: bool):
    state = bool(active)
    _maintenance_components["mixing_fan"] = state
    if isRpiPresent and GPIO is not None:
        GPIO.output(mixerPin, GPIO.LOW if state else GPIO.HIGH)
        print(f"[MAINTENANCE][RPI] mixing fan (GPIO {mixerPin}) -> {'ON' if state else 'OFF'}")
    else:
        print(f"[MAINTENANCE][DUMMY] mixing fan -> {'ON' if state else 'OFF'}")


def _apply_maintenance_bleed_valve(target_percent):
    target_level, target_opening = _validate_bleed_valve_opening(target_percent)
    current_level = _nearest_bleed_valve_level(_maintenance_components.get("bleed_valve", 0))
    if current_level == target_level:
        _maintenance_components["bleed_valve"] = target_opening
        return

    level_diff = target_level - current_level
    direction = CCW if level_diff > 0 else CW
    total_steps = abs(level_diff) * STEPS_PER_POSITION
    direction_str = "CCW" if level_diff > 0 else "CW"

    if isRpiPresent and GPIO is not None:
        print(f"[MAINTENANCE][RPI] bleed valve stepper -> {target_opening}% ({direction_str}, {total_steps} steps)")
        _step_bleed_valve_motor(direction, total_steps)
    else:
        print(f"[MAINTENANCE][DUMMY] bleed valve stepper -> {target_opening}% ({direction_str}, {total_steps} steps)")

    _maintenance_components["bleed_valve"] = target_opening
    try:
        from app.models import save_motor_state
        save_motor_state("bleed_valve", target_level)
    except Exception:
        pass


def enter_maintenance_mode() -> dict:
    """
    Enter isolated maintenance mode:
    - Snapshots all normal-mode hardware and automated control states.
    - Cancels pending automated timers (mixer shutdown, pump start/stop, refill cycle) so they do not fire.
    - Pauses automated control loops until exit_maintenance_mode() is called.
    Idempotent if already in maintenance mode (preserves original normal-mode snapshot).
    """
    global maintenanceModeActive, _maintenance_snapshot, _mixer_timer
    with _maintenance_lock:
        if maintenanceModeActive:
            return get_maintenance_state()

        now = time.monotonic()
        paused_valve_open_target = _valve_open_cycle_target
        paused_valve_open_refill_active = bool(_valve_open_refill_active)
        paused_valve_open_remaining = (
            max(0.0, _valve_open_deadline - now)
            if (_valve_open_cycle_target is not None and _valve_open_deadline is not None)
            else None
        )
        paused_valve_refill_target = _valve_refill_active
        paused_valve_refill_remaining = (
            max(0.0, _valve_refill_deadline - now)
            if (_valve_refill_active is not None and _valve_refill_deadline is not None)
            else None
        )
        paused_valve_90_wait_remaining = (
            max(0.0, _valve_90_wait_deadline - now)
            if (_valve_90_wait_timer is not None and _valve_90_wait_deadline is not None)
            else None
        )
        paused_valve_90_pump_stop_remaining = (
            max(0.0, _valve_90_pump_stop_deadline - now)
            if (_valve_90_pump_active and _valve_90_pump_stop_deadline is not None)
            else None
        )

        # Cancel pending automated timers so they cannot override manual testing
        with _mixer_lock:
            if _mixer_timer is not None:
                try:
                    _mixer_timer.cancel()
                except Exception:
                    pass
                _mixer_timer = None
        cancel_pump_timers()

        normal_components = _current_normal_component_states()
        _maintenance_snapshot = {
            "components": dict(normal_components),
            "heatingSystemActive": bool(heatingSystemActive),
            "coolingSystemActive": bool(coolingSystemActive),
            "peltiersActive": bool(peltiersActive or coolingSystemActive),
            "_peltiers_always_on": bool(_peltiers_always_on),
            "heaterActive": bool(heaterActive),
            "heatingValveOpen": bool(heatingValvePosition == 100),
            "coolingValveOpen": bool(coolingValvePosition == 100),
            "heatingValvePosition": int(heatingValvePosition),
            "coolingValvePosition": int(coolingValvePosition),
            "heatingValve90Origin": heatingValve90Origin,
            "coolingValve90Origin": coolingValve90Origin,
            "heatingPumpActive": bool(heatingPumpActive),
            "coolingPumpActive": bool(coolingPumpActive),
            "mixerActive": bool(mixerActive),
            "mixingFanActive": bool(mixingFanActive),
            "dosvcounter": int(_dosvcounter),
            "doSolenoidValveOpen": bool(doSolenoidValveOpen),
            "doBleedValvePercent": float(doBleedValvePercent),
            "aeratorFanActive": bool(aeratorFanActive),
            "last_temp_system": last_temp_system,
            "_active_temp_control_mode": _active_temp_control_mode,
            "_temp_regulation_focus": _temp_regulation_focus,
            "_last_main_temp_setpoint": _last_main_temp_setpoint,
            "_heating_disabled_by_mixing": bool(_heating_disabled_by_mixing),
            "_cooling_disabled_by_mixing": bool(_cooling_disabled_by_mixing),
            "_heating_tank_adjusting": bool(_heating_tank_adjusting),
            "_heating_pump_cooldown_active": bool(_heating_pump_cooldown_active),
            "paused_valve_open_target": paused_valve_open_target,
            "paused_valve_open_refill_active": paused_valve_open_refill_active,
            "paused_valve_open_remaining": paused_valve_open_remaining,
            "paused_valve_refill_target": paused_valve_refill_target,
            "paused_valve_refill_remaining": paused_valve_refill_remaining,
            "paused_valve_90_wait_remaining": paused_valve_90_wait_remaining,
            "paused_valve_90_pump_stop_remaining": paused_valve_90_pump_stop_remaining,
        }

        _maintenance_components.clear()
        _maintenance_components.update(normal_components)
        _maintenance_valve_origins["heating_valve"] = heatingValve90Origin
        _maintenance_valve_origins["cooling_valve"] = coolingValve90Origin
        maintenanceModeActive = True
        print("[MAINTENANCE] Entered maintenance mode - automated controls paused, normal state snapshotted")
        return get_maintenance_state()


def exit_maintenance_mode() -> dict:
    """
    Exit maintenance mode and revert all physical hardware states and software flags
    back to the exact pre-maintenance normal-mode snapshot.
    """
    global maintenanceModeActive, _maintenance_snapshot
    global heatingSystemActive, coolingSystemActive, peltiersActive, _peltiers_always_on, heaterActive
    global heatingValveOpen, coolingValveOpen, heatingValvePosition, coolingValvePosition
    global heatingValve90Origin, coolingValve90Origin
    global _last_synced_heating_valve_open, _last_synced_cooling_valve_open
    global heatingPumpActive, coolingPumpActive, mixerActive, mixingFanActive
    global _dosvcounter, doSolenoidValveOpen, doBleedValvePercent, aeratorFanActive, aeratorCoolerFanActive
    global last_temp_system, _active_temp_control_mode, _temp_regulation_focus, _last_main_temp_setpoint
    global _heating_disabled_by_mixing, _cooling_disabled_by_mixing
    global _heating_tank_adjusting, _heating_pump_cooldown_active
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline
    global _valve_90_pump_stop_timer, _valve_90_pump_active, _valve_90_pump_stop_deadline

    with _maintenance_lock:
        if not maintenanceModeActive:
            return get_maintenance_state()

        snapshot = _maintenance_snapshot or {}
        saved = snapshot.get("components", _current_normal_component_states())

        # 1. Revert stepper valves physically ONLY if their physical position changed
        # Safety: if main tank sensor N/A lockout is active, force both heating and cooling valves CLOSED (0%)
        target_heat_valve = 0 if _main_temp_sensor_na_lockout else saved["heating_valve"]
        target_cool_valve = 0 if _main_temp_sensor_na_lockout else saved["cooling_valve"]
        _apply_maintenance_heating_valve(target_heat_valve)
        _apply_maintenance_cooling_valve(target_cool_valve)
        _apply_maintenance_bleed_valve(saved.get("bleed_valve", 0))

        # 2. Revert heater relay (force OFF if heating tank sensor N/A lockout is active)
        target_heater = False if _heating_tank_sensor_na_lockout else saved["heater"]
        _apply_maintenance_heater(target_heater)

        # 3. Revert all 8 peltier modules
        _apply_maintenance_peltiers(saved["peltiers"])

        # 4. Revert aerator solenoid valves 1 & 2
        _apply_maintenance_aerator_valve(1, saved["aerator_valve_1"])
        _apply_maintenance_aerator_valve(2, saved["aerator_valve_2"])

        # 5. Revert heating & cooling tank water pumps
        _apply_maintenance_heating_pump(saved["heating_pump"])
        _apply_maintenance_cooling_pump(saved["cooling_pump"])

        # 6. Revert mixing fan
        _apply_maintenance_mixing_fan(saved["mixing_fan"])

        # 7. Restore normal-mode software state variables from snapshot
        heatingSystemActive = False if _main_temp_sensor_na_lockout else snapshot.get("heatingSystemActive", False)
        coolingSystemActive = False if _main_temp_sensor_na_lockout else snapshot.get("coolingSystemActive", saved["peltiers"])
        peltiersActive = snapshot.get("peltiersActive", saved["peltiers"])
        _peltiers_always_on = snapshot.get("_peltiers_always_on", False)
        heaterActive = False if _heating_tank_sensor_na_lockout else snapshot.get("heaterActive", saved["heater"])

        heatingValvePosition = int(target_heat_valve)
        coolingValvePosition = int(target_cool_valve)
        heatingValveOpen = (heatingValvePosition == 100)
        coolingValveOpen = (coolingValvePosition == 100)
        _last_synced_heating_valve_open = heatingValveOpen
        _last_synced_cooling_valve_open = coolingValveOpen
        heatingValve90Origin = None if _main_temp_sensor_na_lockout else _maintenance_valve_origins.get("heating_valve")
        coolingValve90Origin = None if _main_temp_sensor_na_lockout else _maintenance_valve_origins.get("cooling_valve")

        heatingPumpActive = snapshot.get("heatingPumpActive", saved["heating_pump"])
        coolingPumpActive = snapshot.get("coolingPumpActive", saved["cooling_pump"])
        mixerActive = snapshot.get("mixerActive", saved["mixing_fan"])
        mixingFanActive = snapshot.get("mixingFanActive", saved["mixing_fan"])
        _dosvcounter = snapshot.get("dosvcounter", _dosvcounter)
        doSolenoidValveOpen = snapshot.get("doSolenoidValveOpen", _dosvcounter > 0)
        doBleedValvePercent = float(snapshot.get("doBleedValvePercent", saved.get("bleed_valve", 0)))
        aeratorFanActive = snapshot.get("aeratorFanActive", _dosvcounter > 0)
        aeratorCoolerFanActive = aeratorFanActive
        last_temp_system = snapshot.get("last_temp_system", last_temp_system)
        _active_temp_control_mode = snapshot.get("_active_temp_control_mode", _active_temp_control_mode)
        _temp_regulation_focus = snapshot.get("_temp_regulation_focus", _temp_regulation_focus)
        _last_main_temp_setpoint = snapshot.get("_last_main_temp_setpoint", _last_main_temp_setpoint)
        _heating_disabled_by_mixing = snapshot.get("_heating_disabled_by_mixing", False)
        _cooling_disabled_by_mixing = snapshot.get("_cooling_disabled_by_mixing", False)
        _heating_tank_adjusting = snapshot.get("_heating_tank_adjusting", False)
        _heating_pump_cooldown_active = snapshot.get("_heating_pump_cooldown_active", False)

        paused_open_target = snapshot.get("paused_valve_open_target")
        paused_open_refill = snapshot.get("paused_valve_open_refill_active", False)
        paused_open_rem = snapshot.get("paused_valve_open_remaining")
        paused_refill_target = snapshot.get("paused_valve_refill_target")
        paused_refill_rem = snapshot.get("paused_valve_refill_remaining")
        paused_90_wait_rem = snapshot.get("paused_valve_90_wait_remaining")
        paused_90_pump_stop_rem = snapshot.get("paused_valve_90_pump_stop_remaining")

        maintenanceModeActive = False
        _maintenance_snapshot = None

        global _startup_maintenance_pending, _startup_app_ref
        should_begin_startup = bool(_startup_maintenance_pending)
        startup_app = _startup_app_ref
        if should_begin_startup:
            _startup_maintenance_pending = False
            _startup_app_ref = None
            begin_initial_startup(startup_app)
            print("[MAINTENANCE] Exited initial startup maintenance mode - starting usual normal operation")
            _emit_thermal_status_update()
            return get_maintenance_state()

        # 8. Resume any paused valve/refill or 90%-closed top-up timers
        with _pump_lock:
            if not _main_temp_sensor_na_lockout and paused_refill_target is not None and paused_refill_rem is not None:
                rem = max(0.01, float(paused_refill_rem))
                _valve_refill_active = paused_refill_target
                _valve_refill_deadline = time.monotonic() + rem
                _valve_refill_timer = threading.Timer(rem, _on_valve_refill_complete, args=(paused_refill_target,))
                _valve_refill_timer.daemon = True
                _valve_refill_timer.start()
            elif not _main_temp_sensor_na_lockout and paused_open_target is not None and paused_open_rem is not None:
                _ensure_valve_open_cycle(
                    paused_open_target,
                    duration=max(0.01, float(paused_open_rem)),
                    run_pumps_during_open=bool(paused_open_refill),
                )
            elif not _main_temp_sensor_na_lockout and paused_90_pump_stop_rem is not None:
                rem = max(0.01, float(paused_90_pump_stop_rem))
                _valve_90_pump_active = True
                _valve_90_pump_stop_deadline = time.monotonic() + rem
                _valve_90_pump_stop_timer = threading.Timer(rem, _on_valve_90_pump_stop)
                _valve_90_pump_stop_timer.daemon = True
                _valve_90_pump_stop_timer.start()
            elif not _main_temp_sensor_na_lockout and paused_90_wait_rem is not None:
                _ensure_valve_90_pump_cycle(wait_duration=max(0.01, float(paused_90_wait_rem)))

        print("[MAINTENANCE] Exited maintenance mode - all component states reverted to normal operation")
        _emit_thermal_status_update()
        return get_maintenance_state()


def set_maintenance_component(component: str, state) -> dict:
    """
    Manually control an individual hardware component while in maintenance mode.
    Supported components:
      - 'heater'             : ON (True) / OFF (False)
      - 'heating_valve'      : discrete position percentage (0, 90, or 100)
      - 'cooling_valve'      : discrete position percentage (0, 90, or 100)
      - 'peltiers'           : ON (True) / OFF (False) for all 8 peltier modules at once
      - 'aerator_valve_1'    : OPEN (True) / CLOSED (False) for 1st aerator solenoid valve
      - 'aerator_valve_2'    : OPEN (True) / CLOSED (False) for 2nd aerator solenoid valve
      - 'aerator_valves_both': OPEN (True) / CLOSED (False) for both aerator solenoid valves
      - 'bleed_valve'        : discrete opening percentage (0, 50, or 100)
      - 'heating_pump'       : ON (True) / OFF (False) for heating tank water pump
      - 'cooling_pump'       : ON (True) / OFF (False) for cooling tank water pump
      - 'mixing_fan'         : ON (True) / OFF (False) for mixing fan
    """
    with _maintenance_lock:
        if not maintenanceModeActive:
            raise RuntimeError("Maintenance mode is not active")

        if component == "bleed_valve":
            _apply_maintenance_bleed_valve(state)
            return get_maintenance_state()
        if component == "heating_valve":
            _apply_maintenance_heating_valve(state)
            return get_maintenance_state()
        if component == "cooling_valve":
            _apply_maintenance_cooling_valve(state)
            return get_maintenance_state()

        desired = bool(state)
        if component == "heater":
            _apply_maintenance_heater(desired)
            _emit_thermal_status_update()
        elif component == "peltiers":
            _apply_maintenance_peltiers(desired)
            _emit_thermal_status_update()
        elif component == "aerator_valve_1":
            _apply_maintenance_aerator_valve(1, desired)
        elif component == "aerator_valve_2":
            _apply_maintenance_aerator_valve(2, desired)
        elif component in ("aerator_valves_both", "aerator_both"):
            _apply_maintenance_aerator_valve(1, desired)
            _apply_maintenance_aerator_valve(2, desired)
        elif component == "heating_pump":
            _apply_maintenance_heating_pump(desired)
        elif component == "cooling_pump":
            _apply_maintenance_cooling_pump(desired)
        elif component == "mixing_fan":
            _apply_maintenance_mixing_fan(desired)
        else:
            raise ValueError(f"Unknown maintenance component: {component}")

        return get_maintenance_state()


def cleanupGpio():
    """
    Disable stepper motor driver (ENABLE pin HIGH), turn off heater relay,
    cancel mixer and water pump timers, turn off pumps and mixer, and cleanup GPIO pins on shutdown.
    """
    global bleedValveDriverEnabled, _mixer_timer, heatingSystemActive, coolingSystemActive
    global _heating_tank_adjusting, _heating_pump_cooldown_active
    global pigpio_pi, ledPwm, mosfet, maintenanceModeActive, _maintenance_snapshot
    global _startup_maintenance_pending, _startup_app_ref, _system_startup_initialized
    global _peltiers_always_on, startupPhase, _active_temp_control_mode, _temp_regulation_focus, _last_main_temp_setpoint
    global _dosvcounter, doSolenoidValveOpen
    global _heating_tank_consecutive_na, _heating_tank_sensor_na_lockout
    global _main_temp_consecutive_na, _main_temp_sensor_na_lockout
    maintenanceModeActive = False
    _startup_maintenance_pending = False
    _startup_app_ref = None
    _system_startup_initialized = False
    _maintenance_snapshot = None
    _peltiers_always_on = False
    startupPhase = STARTUP_PHASE_IDLE
    _active_temp_control_mode = None
    _temp_regulation_focus = None
    _last_main_temp_setpoint = None
    _dosvcounter = 0
    doSolenoidValveOpen = False
    _heating_tank_consecutive_na = 0
    _heating_tank_sensor_na_lockout = False
    _main_temp_consecutive_na = 0
    _main_temp_sensor_na_lockout = False
    if _mixer_timer is not None:
        try:
            _mixer_timer.cancel()
            _mixer_timer = None
        except Exception:
            pass

    cancel_pump_timers()
    _heating_tank_adjusting = False
    _heating_pump_cooldown_active = False

    with _heating_lock:
        heatingSystemActive = False
        _set_heater_relay(False)

    heatingPump(False)
    coolingPump(False)
    coolingSystemActive = False
    _set_peltiers_relay(False)
    mixer(False)
    mainValve(False)
    setAeratorFan(False)

    if isRpiPresent and GPIO is not None:
        try:
            print("[RPI] Closing source valve...")
            GPIO.output(sourceValvePin, GPIO.HIGH)
        except Exception as e:
            logging.warning(f"[RPI] Exception while resetting source valve: {e}")
        try:
            print("[RPI] Disabling heating and cooling valve stepper drivers...")
            GPIO.output(heatValveEnablePin, MOTOR_DISABLE)
            GPIO.output(coolValveEnablePin, MOTOR_DISABLE)
        except Exception as e:
            logging.warning(f"[RPI] Exception while disabling valve stepper drivers: {e}")
        try:
            print("[RPI] Turning off peltier cooling elements (8 modules)...")
            for pin in PELTIER_PINS:
                GPIO.output(pin, GPIO.HIGH)
        except Exception as e:
            logging.warning(f"[RPI] Exception while resetting cooling peltiers: {e}")
        try:
            print("[RPI] Closing aerator solenoid valves (2 valves)...")
            GPIO.output(doSolenoidValve1, GPIO.HIGH)
            GPIO.output(doSolenoidValve2, GPIO.HIGH)
        except Exception as e:
            logging.warning(f"[RPI] Exception while resetting aerator valves: {e}")
        try:
            print("[RPI] Turning off heating and cooling tank water pumps...")
            GPIO.output(heatingPumpPin, GPIO.HIGH)
            GPIO.output(coolingPumpPin, GPIO.HIGH)
        except Exception as e:
            logging.warning(f"[RPI] Exception while resetting water pumps: {e}")
        try:
            print("[RPI] Turning off heater relay and mixer...")
            GPIO.output(heatingSystemPin, GPIO.LOW)
            GPIO.output(mixerPin, GPIO.HIGH)
        except Exception as e:
            logging.warning(f"[RPI] Exception while resetting heater/mixer: {e}")
        try:
            if pigpio_pi is not None:
                print("[RPI] Stopping pigpio LED PWM...")
                try:
                    pigpio_pi.set_PWM_dutycycle(ledPWMPin, 0)
                except Exception:
                    pass
                try:
                    pigpio_pi.stop()
                except Exception:
                    pass
                pigpio_pi = None
            if ledPwm is not None:
                print("[RPI] Stopping LED PWM...")
                try:
                    if hasattr(ledPwm, "ChangeDutyCycle"):
                        ledPwm.ChangeDutyCycle(0)
                except Exception:
                    pass
                try:
                    if hasattr(ledPwm, "stop"):
                        ledPwm.stop()
                except Exception:
                    pass
                ledPwm = None
                mosfet = None
        except Exception as e:
            logging.warning(f"[RPI] Exception while stopping LED PWM: {e}")
        try:
            print("[RPI] Disabling bleed valve motor driver (pin HIGH)...")
            GPIO.output(bleedValveEnablePin, GPIO.HIGH)
            bleedValveDriverEnabled = False
        except Exception as e:
            logging.warning(f"[RPI] Exception while disabling motor driver: {e}")
        try:
            print("[RPI] Cleaning up GPIO pins...")
            GPIO.cleanup()
        except Exception as e:
            logging.warning(f"[RPI] Exception while cleaning up GPIO: {e}")


atexit.register(cleanupGpio)
