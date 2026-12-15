import atexit
import math
import random
import time
import logging
import threading

# Timing configuration for mixing and water pump refill cycles
MIXER_SHUTDOWN_DELAY = 10.0          # Run-on time in seconds for mixer after cooling/heating stops
VALVE_OPEN_MAX_DURATION = 50.0       # Seconds valve stays open before closing to refill tank
PUMP_REFILL_DURATION = 90.0          # Seconds refill pump runs after 50s valve open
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

# Stepper valve parameters (fully closed 0% or fully open 100% only)
VALVE_STEP_AMOUNT = 106
VALVE_STEPS = 106
HEAT_VALVE_STEP_AMOUNT = 180
HEAT_VALVE_STEPS = 180
COOL_VALVE_STEP_AMOUNT = 180
COOL_VALVE_STEPS = 180

WATER_VALVE_POSITIONS = (0, 100)  # 0=fully closed, 100=fully open
VALVE_STEP_DELAY = 0.001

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
_peltiers_always_on = True
coolingValveOpen = True   # Initial stored value: OPEN (100%) for cooling
coolingValvePosition = 100  # 0 (closed) or 100 (fully open)
_last_synced_cooling_valve_open = True

heatingSystemActive = False
heatingValveOpen = False  # Initial stored value: CLOSED (0%) for heating
heatingValvePosition = 0   # 0 (closed) or 100 (fully open)
_last_synced_heating_valve_open = False

heaterActive = False
heatingPumpActive = False
coolingPumpActive = False
mixerActive = False
mixingFanActive = False
last_temp_system = "cooling"  # Tracks last active temperature system ("heating" or "cooling")
_active_thermal_system = None     # None, "heating", or "cooling" (from room temp vs setpoint, or main temp fallback)
_active_open_valve = None         # None, "heating", or "cooling" (which valve is currently open continuously)
_active_temp_control_mode = None  # None, "heating", "cooling", "heating_standby", "cooling_standby"
_temp_regulation_focus = None     # Mirrors _active_thermal_system ("heating", "cooling", or None)
_last_main_temp_setpoint = None   # Tracks last main tank setpoint to detect setpoint changes

# Initial startup & full adjustment phase state
STARTUP_PHASE_IDLE = "idle"
STARTUP_PHASE_HEATING_TANK_ADJUST = "heating_tank_adjust"
STARTUP_PHASE_MAIN_ADJUST = "main_adjust"
STARTUP_PHASE_RUNNING = "running"

startupPhase = STARTUP_PHASE_IDLE
_startup_heating_tank_ready = False
_startup_main_temp_ready = False
_startup_do_ready = False

# 50-second valve-open / 90-second tank-refill cycle state
_valve_open_timer = None
_valve_refill_timer = None
_valve_open_cycle_target = None  # "heating" or "cooling" or None
_valve_refill_active = None      # "heating" or "cooling" or None
_valve_open_deadline = None
_valve_refill_deadline = None

# Heating tank sensor-based control constants (no user setpoint; derived from main tank setpoint, capped at 38C cutoff / 40C max)
HEATING_TANK_SETPOINT_OFFSET = 6.0     # Heating tank heats up to +6C above main setpoint when main_temp < setpoint - 0.5C
HEATING_TANK_COLD_ROOM_OFFSET = 2.0    # Heating tank heats up to +2C above main setpoint when main_temp >= setpoint - 0.5C and room_temp <= setpoint - 0.2C
HEATING_TANK_WARM_ROOM_OFFSET = 0.0    # Heating tank floor (>= setpoint) when main_temp >= setpoint - 0.5C and room_temp > setpoint - 0.2C
HEATING_TANK_HARD_CUTOFF = 38.0        # Disable immersion heater immediately if heating tank reaches 38C
HEATING_TANK_MAX_SAFE_TEMP = 40.0      # Heating tank must never exceed 40C
_heating_tank_adjusting = False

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
    if desired:
        _sync_valve_position_from_legacy_flag("heating")
        if heatingValvePosition != 0 or heatingValveOpen:
            print("[SAFETY] Heater enable BLOCKED - heating valve is currently open")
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
    """Cancel any pending valve-open/refill cycle or water pump timers."""
    global _heating_pump_start_timer, _heating_pump_stop_timer
    global _cooling_pump_start_timer, _cooling_pump_stop_timer
    global _valve_open_timer, _valve_refill_timer
    global _valve_open_cycle_target, _valve_refill_active
    global _valve_open_deadline, _valve_refill_deadline
    with _pump_lock:
        for attr in (
            "_heating_pump_start_timer",
            "_heating_pump_stop_timer",
            "_cooling_pump_start_timer",
            "_cooling_pump_stop_timer",
            "_valve_open_timer",
            "_valve_refill_timer",
        ):
            timer = globals().get(attr)
            if timer is not None:
                try:
                    timer.cancel()
                except Exception:
                    pass
                globals()[attr] = None
        _valve_open_cycle_target = None
        _valve_refill_active = None
        _valve_open_deadline = None
        _valve_refill_deadline = None


def _cancel_valve_open_timer():
    """Cancel only the active 50-second valve-open timer without stopping an in-progress closed-valve refill."""
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline
    with _pump_lock:
        if _valve_open_timer is not None:
            try:
                _valve_open_timer.cancel()
            except Exception:
                pass
            _valve_open_timer = None
        _valve_open_cycle_target = None
        _valve_open_deadline = None


def _stop_valve_cycle(mode: str = None, stop_refill: bool = True):
    """
    Stop the 50s valve-open timer and (optionally) the closed-valve refill pump cycle
    for `mode` ('heating', 'cooling', or None for both).
    """
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline
    with _pump_lock:
        if mode is None or _valve_open_cycle_target == mode:
            if _valve_open_timer is not None:
                try:
                    _valve_open_timer.cancel()
                except Exception:
                    pass
                _valve_open_timer = None
            _valve_open_cycle_target = None
            _valve_open_deadline = None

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
            if was_refilling == "heating":
                heatingPump(False)
            elif was_refilling == "cooling":
                coolingPump(False)


def _on_valve_refill_complete(mode: str):
    """
    Called after PUMP_REFILL_DURATION (90s) of tank refilling:
    Turns off the pump, then reopens whichever valve is designated as `_active_open_valve`
    to continue the 50s open / 90s refill continuous circulation cycle.
    """
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout or _valve_refill_active != mode:
            return
        _valve_refill_timer = None
        _valve_refill_active = None
        _valve_refill_deadline = None

        if mode == "heating":
            heatingPump(False)
            print(f"[CONTROL] Heating tank {PUMP_REFILL_DURATION}s refill complete - pump turned OFF")
        else:
            coolingPump(False)
            print(f"[CONTROL] Cooling tank {PUMP_REFILL_DURATION}s refill complete - pump turned OFF")

        if _active_open_valve == "heating":
            setCoolingValvePosition(0)
            setHeatingValvePosition(100)
            _ensure_valve_open_cycle("heating")
            print(
                f"[CONTROL] Reopening heating valve (100%) "
                f"(next refill check in {VALVE_OPEN_MAX_DURATION}s)"
            )
        elif _active_open_valve == "cooling":
            setHeatingValvePosition(0)
            setCoolingValvePosition(100)
            _ensure_valve_open_cycle("cooling")
            print(
                f"[CONTROL] Reopening cooling valve (100%) "
                f"(next refill check in {VALVE_OPEN_MAX_DURATION}s)"
            )


def _on_valve_open_timeout(mode: str):
    """
    Called when the currently open heating/cooling valve has remained fully open for
    VALVE_OPEN_MAX_DURATION (50s):
    Closes the valve fully (0%), turns ON the corresponding tank pump for PUMP_REFILL_DURATION (90s),
    then turns the pump OFF and reopens the active valve to repeat continuously.
    """
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline
    with _pump_lock:
        if maintenanceModeActive or _main_temp_sensor_na_lockout:
            return
        if _valve_open_cycle_target != mode or _active_open_valve != mode:
            return
        _valve_open_timer = None
        _valve_open_cycle_target = None
        _valve_open_deadline = None

        if mode == "heating":
            print(
                f"[CONTROL] Heating valve open for {VALVE_OPEN_MAX_DURATION}s - "
                f"closing heating valve and running heating pump for {PUMP_REFILL_DURATION}s"
            )
            setHeatingValvePosition(0)
            _valve_refill_active = "heating"
            heatingPump(True)
        else:
            print(
                f"[CONTROL] Cooling valve open for {VALVE_OPEN_MAX_DURATION}s - "
                f"closing cooling valve and running cooling pump for {PUMP_REFILL_DURATION}s"
            )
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


def _ensure_valve_open_cycle(mode: str, duration: float = None):
    """
    Ensure the 50-second valve-open timer is running for `mode` ('heating' or 'cooling').
    Does not reset an already running timer for the same mode.
    """
    global _valve_open_timer, _valve_open_cycle_target, _valve_open_deadline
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
        _valve_open_timer = threading.Timer(wait_secs, _on_valve_open_timeout, args=(mode,))
        _valve_open_timer.daemon = True
        _valve_open_timer.start()
        print(
            f"[CONTROL] {mode.capitalize()} valve fully opened - will close and refill for "
            f"{PUMP_REFILL_DURATION}s after {wait_secs}s"
        )


def _set_active_open_valve(target_valve: str):
    """
    Designate `target_valve` ('heating' or 'cooling') as the single continuously open valve
    (with 50s open / 90s refill pump cycling), ensuring the opposite valve is fully closed (0%).
    """
    global _active_open_valve
    if target_valve not in ("heating", "cooling"):
        raise ValueError(f"Invalid target valve: {target_valve}")
    other_valve = "cooling" if target_valve == "heating" else "heating"
    with _pump_lock:
        if _active_open_valve != target_valve:
            _stop_valve_cycle(other_valve, stop_refill=True)
            _active_open_valve = target_valve

        if other_valve == "heating":
            setHeatingValvePosition(0)
        else:
            setCoolingValvePosition(0)

        if _valve_refill_active == target_valve:
            # Target tank is currently refilling -> keep its valve closed until refill finishes
            if target_valve == "heating":
                setHeatingValvePosition(0)
            else:
                setCoolingValvePosition(0)
        else:
            if target_valve == "heating":
                setHeatingValvePosition(100)
            else:
                setCoolingValvePosition(100)
            _ensure_valve_open_cycle(target_valve)


def _schedule_heating_pump_after_valve_open():
    """Compatibility helper that starts the 50s open -> close -> 90s refill cycle for heating."""
    _ensure_valve_open_cycle("heating")


def _schedule_cooling_pump_after_valve_open():
    """Compatibility helper that starts the 50s open -> close -> 90s refill cycle for cooling."""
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
    if desired:
        _sync_valve_position_from_legacy_flag("heating")
        if heatingValvePosition != 0 or heatingValveOpen:
            print("[SAFETY][RPI] Heater enable BLOCKED - heating valve is currently open")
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
    Validate a discrete heating/cooling valve position (0 or 100).
    - 0   : fully closed
    - 100 : fully open
    Raises ValueError for invalid values (including booleans and removed 90% state).
    """
    if isinstance(value, bool):
        raise ValueError("Valve position must be one of 0, 100")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Valve position must be one of 0, 100") from exc
    for pos in WATER_VALVE_POSITIONS:
        if abs(numeric - pos) < 1e-6:
            return int(pos)
    raise ValueError("Valve position must be one of 0, 100")


def _encode_water_valve_db_state(position: int) -> int:
    """Encode valve position to motor_state integer (0=closed, 1=open)."""
    return 1 if int(position) == 100 else 0


def _decode_water_valve_db_state(saved_val, default_pos: int) -> int:
    """Decode motor_state integer back to position (0 or 100)."""
    if saved_val is None:
        return default_pos
    val = int(saved_val)
    if val == 0:
        return 0
    if val in (1, 100):
        return 100
    # Legacy 90%-closed DB values (2, 3, 90) safely fall back to default_pos
    return default_pos


def _sync_valve_position_from_legacy_flag(valve: str):
    """
    Sync `heatingValvePosition` / `coolingValvePosition` if external code or a test
    mutated the legacy boolean `heatingValveOpen` / `coolingValveOpen` directly.
    """
    global heatingValvePosition, _last_synced_heating_valve_open
    global coolingValvePosition, _last_synced_cooling_valve_open
    if valve == "heating":
        if bool(heatingValveOpen) != bool(_last_synced_heating_valve_open):
            heatingValvePosition = 100 if heatingValveOpen else 0
            _last_synced_heating_valve_open = bool(heatingValveOpen)
    elif valve == "cooling":
        if bool(coolingValveOpen) != bool(_last_synced_cooling_valve_open):
            coolingValvePosition = 100 if coolingValveOpen else 0
            _last_synced_cooling_valve_open = bool(coolingValveOpen)


def _compute_water_valve_move(valve: str, current_pos: int, target_pos: int):
    """
    Compute a single (direction, steps) step move for a heating or cooling
    stepper valve between positions {0 (closed), 100 (fully open)}.
    """
    if current_pos == target_pos:
        return None, 0

    if valve == "heating":
        open_dir = HEAT_VALVE_OPEN_DIR
        close_dir = HEAT_VALVE_CLOSE_DIR
        full_steps = HEAT_VALVE_STEP_AMOUNT
    elif valve == "cooling":
        open_dir = COOL_VALVE_OPEN_DIR
        close_dir = COOL_VALVE_CLOSE_DIR
        full_steps = COOL_VALVE_STEP_AMOUNT
    else:
        raise ValueError(f"Unknown valve type: {valve}")

    if current_pos == 100 and target_pos == 0:
        return close_dir, full_steps
    if current_pos == 0 and target_pos == 100:
        return open_dir, full_steps

    raise ValueError(f"Unsupported transition {current_pos} -> {target_pos}")


def _compute_water_valve_moves(valve: str, current_pos: int, target_pos: int):
    """
    Compute the ordered sequence of stepper moves [(from_pos, to_pos, direction, steps), ...]
    for moving a heating or cooling stepper valve between positions {0 (closed), 100 (fully open)}.
    """
    if current_pos == target_pos:
        return []
    direction, steps = _compute_water_valve_move(valve, current_pos, target_pos)
    if steps == 0:
        return []
    return [(current_pos, target_pos, direction, steps)]


def _water_valve_label(pos: int) -> str:
    if pos == 100:
        return "OPEN (100%)"
    return "CLOSED (0%)"


def setRpiCoolingValvePosition(target_position: int):
    global coolingValveOpen, coolingValvePosition, _last_synced_cooling_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("cooling")
    moves = _compute_water_valve_moves("cooling", coolingValvePosition, target_pos)
    if not moves:
        return
    for from_pos, to_pos, direction, steps in moves:
        action_str = f"OPENING (dir={COOL_VALVE_OPEN_DIR})" if direction == COOL_VALVE_OPEN_DIR else f"CLOSING (dir={COOL_VALVE_CLOSE_DIR})"
        print(
            f"[RPI] cooling valve stepper -> {action_str} {steps} steps "
            f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
        )
        if isRpiPresent and GPIO is not None:
            _step_valve_motor(coolValveEnablePin, coolValveDirPin, coolValvePulPin, direction, steps)
        coolingValvePosition = to_pos
        coolingValveOpen = (to_pos == 100)
        _last_synced_cooling_valve_open = coolingValveOpen
    try:
        from app.models import save_motor_state
        save_motor_state("cooling_valve", _encode_water_valve_db_state(coolingValvePosition))
    except Exception:
        pass


def setDummyCoolingValvePosition(target_position: int):
    global coolingValveOpen, coolingValvePosition, _last_synced_cooling_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("cooling")
    moves = _compute_water_valve_moves("cooling", coolingValvePosition, target_pos)
    if not moves:
        return
    for from_pos, to_pos, direction, steps in moves:
        coolingValvePosition = to_pos
        coolingValveOpen = (to_pos == 100)
        _last_synced_cooling_valve_open = coolingValveOpen
        dir_str = f"dir={direction}"
        print(
            f"[DUMMY] cooling valve stepper -> {_water_valve_label(from_pos)} -> "
            f"{_water_valve_label(to_pos)} ({dir_str}, {steps} steps)"
        )
    try:
        from app.models import save_motor_state
        save_motor_state("cooling_valve", _encode_water_valve_db_state(coolingValvePosition))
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
    global heatingValveOpen, heatingValvePosition, _last_synced_heating_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("heating")
    # Safety interlock: immersion heater can only be ON while heating valve is closed
    if target_pos != 0 and heaterActive:
        print("[SAFETY][RPI] Opening heating valve - disabling immersion heater immediately")
        _set_heater_relay(False)
    moves = _compute_water_valve_moves("heating", heatingValvePosition, target_pos)
    if not moves:
        return
    for from_pos, to_pos, direction, steps in moves:
        action_str = f"OPENING (dir={HEAT_VALVE_OPEN_DIR})" if direction == HEAT_VALVE_OPEN_DIR else f"CLOSING (dir={HEAT_VALVE_CLOSE_DIR})"
        print(
            f"[RPI] heating valve stepper -> {action_str} {steps} steps "
            f"({_water_valve_label(from_pos)} -> {_water_valve_label(to_pos)})"
        )
        if isRpiPresent and GPIO is not None:
            _step_valve_motor(heatValveEnablePin, heatValveDirPin, heatValvePulPin, direction, steps)
        heatingValvePosition = to_pos
        heatingValveOpen = (to_pos == 100)
        _last_synced_heating_valve_open = heatingValveOpen
    try:
        from app.models import save_motor_state
        save_motor_state("heating_valve", _encode_water_valve_db_state(heatingValvePosition))
    except Exception:
        pass


def setDummyHeatingValvePosition(target_position: int):
    global heatingValveOpen, heatingValvePosition, _last_synced_heating_valve_open
    target_pos = _validate_water_valve_position(target_position)
    _sync_valve_position_from_legacy_flag("heating")
    # Safety interlock: immersion heater can only be ON while heating valve is closed
    if target_pos != 0 and heaterActive:
        print("[SAFETY] Opening heating valve - disabling immersion heater immediately")
        _set_heater_relay(False)
    moves = _compute_water_valve_moves("heating", heatingValvePosition, target_pos)
    if not moves:
        return
    for from_pos, to_pos, direction, steps in moves:
        heatingValvePosition = to_pos
        heatingValveOpen = (to_pos == 100)
        _last_synced_heating_valve_open = heatingValveOpen
        dir_str = f"dir={direction}"
        print(
            f"[DUMMY] heating valve stepper -> {_water_valve_label(from_pos)} -> "
            f"{_water_valve_label(to_pos)} ({dir_str}, {steps} steps)"
        )
    try:
        from app.models import save_motor_state
        save_motor_state("heating_valve", _encode_water_valve_db_state(heatingValvePosition))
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
    Supports 2 positions: 0 (closed) and 100 (fully open).
    """
    global coolingValveOpen, coolingValvePosition, _last_synced_cooling_valve_open
    global heatingValveOpen, heatingValvePosition, _last_synced_heating_valve_open

    def _do_init():
        global coolingValveOpen, coolingValvePosition, _last_synced_cooling_valve_open
        global heatingValveOpen, heatingValvePosition, _last_synced_heating_valve_open
        try:
            from app.models import load_motor_state, init_motor_state
            init_motor_state()
            saved_cool = load_motor_state("cooling_valve")
            cool_pos = _decode_water_valve_db_state(saved_cool, default_pos=100)
            coolingValvePosition = cool_pos
            coolingValveOpen = (cool_pos == 100)
            _last_synced_cooling_valve_open = coolingValveOpen

            saved_heat = load_motor_state("heating_valve")
            heat_pos = _decode_water_valve_db_state(saved_heat, default_pos=0)
            heatingValvePosition = heat_pos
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
#   Main Tank Temp (heating-tank +6C tier & cooling-stop): +-0.5 °C
#   Valve Enable Threshold (heating/cooling valve enable): +-0.2 °C
#   Room Temp vs Main Setpoint                           : +-0.2 °C
#   Dissolved Oxygen                                     : +-0.3 mg/L

TEMP_TOLERANCE = 0.5          # degC reference band for heating-tank +6C tier & cooling-mode -0.5C stop threshold
VALVE_ENABLE_TOLERANCE = 0.2  # degC either side of setpoint to enable heating/cooling valves
ROOM_TEMP_TOLERANCE = 0.2     # degC either side of setpoint for all room temp vs main tank setpoint comparisons
DO_TOLERANCE   = 0.3          # mg/L either side of setpoint
DO_TRIG_INTERVAL = 30.0
_last_do_trig_time = 0.0

TEMP_CONSECUTIVE_REQUIRED = 3
_temp_consecutive_high = 0
_temp_consecutive_low = 0
_room_consecutive_cold = 0
_room_consecutive_warm = 0
_heating_tank_consecutive_low = 0
_heating_tank_consecutive_optimal = 0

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

def reset_temperature_control_state(preserve_valve_positions: bool = False):
    """Reset consecutive reading counters for temperature/room-temp debouncing, startup state, and heating tank control."""
    global _temp_consecutive_high, _temp_consecutive_low
    global _room_consecutive_cold, _room_consecutive_warm
    global _heating_tank_consecutive_low, _heating_tank_consecutive_optimal
    global _heating_tank_consecutive_na, _heating_tank_sensor_na_lockout
    global _main_temp_consecutive_na, _main_temp_sensor_na_lockout
    global _heating_tank_adjusting
    global _active_thermal_system, _active_open_valve, _active_temp_control_mode
    global _temp_regulation_focus, _last_main_temp_setpoint, _peltiers_always_on
    global startupPhase, _startup_heating_tank_ready, _startup_main_temp_ready, _startup_do_ready
    global heatingValvePosition, _last_synced_heating_valve_open
    global coolingValvePosition, _last_synced_cooling_valve_open
    _temp_consecutive_high = 0
    _temp_consecutive_low = 0
    _room_consecutive_cold = 0
    _room_consecutive_warm = 0
    _heating_tank_consecutive_low = 0
    _heating_tank_consecutive_optimal = 0
    _heating_tank_consecutive_na = 0
    _heating_tank_sensor_na_lockout = False
    _main_temp_consecutive_na = 0
    _main_temp_sensor_na_lockout = False
    _heating_tank_adjusting = False
    _active_thermal_system = None
    _active_open_valve = None
    _active_temp_control_mode = None
    _temp_regulation_focus = None
    _last_main_temp_setpoint = None
    _peltiers_always_on = True
    startupPhase = STARTUP_PHASE_IDLE
    _startup_heating_tank_ready = False
    _startup_main_temp_ready = False
    _startup_do_ready = False
    if not preserve_valve_positions:
        heatingValvePosition = 100 if heatingValveOpen else 0
        _last_synced_heating_valve_open = bool(heatingValveOpen)
        coolingValvePosition = 100 if coolingValveOpen else 0
        _last_synced_cooling_valve_open = bool(coolingValveOpen)
    cancel_pump_timers()


def get_temperature_regulation_focus():
    """Return the current active thermal system ('heating', 'cooling', or None)."""
    return _active_thermal_system


def get_heating_tank_target_temp(
    main_temp_setpoint: float,
    main_temp=None,
    room_temp=None,
    main_tolerance: float = TEMP_TOLERANCE,
    room_tolerance: float = ROOM_TEMP_TOLERANCE,
) -> float:
    """
    Compute the effective immersion heater shutoff target temperature from the main tank setpoint,
    capped at HEATING_TANK_HARD_CUTOFF (38.0C) so the heating tank never exceeds 40.0C:
    - If main tank temperature is valid and below `setpoint - 0.5C` (`main_temp < setpoint - 0.5`):
      target = min(38.0C, setpoint + 6.0C) regardless of room temperature.
    - If main tank temperature is already at/above `setpoint - 0.5C` (`main_temp >= setpoint - 0.5`):
      compare room temperature against setpoint using +-0.2C threshold:
      * room_temp <= setpoint - 0.2C (colder than setpoint): target = min(38.0C, setpoint + 2.0C).
      * otherwise (room_temp warmer >= setpoint + 0.2C, within +-0.2C, or unavailable):
        target = min(38.0C, setpoint) so the heating tank does not drop below setpoint.
    - If main tank temperature is not provided/invalid, defaults to min(38.0C, setpoint + 6.0C).
    """
    try:
        sp = round(float(main_temp_setpoint), 4)
    except (TypeError, ValueError):
        sp = 26.0

    main_valid = not _is_invalid_temp_reading(main_temp)
    room_valid = not _is_invalid_temp_reading(room_temp)

    if main_valid:
        main_val = round(float(main_temp), 4)
        main_low = round(sp - float(main_tolerance), 4)
        room_low = round(sp - float(room_tolerance), 4)
        if main_val < main_low:
            offset = HEATING_TANK_SETPOINT_OFFSET
        elif room_valid and round(float(room_temp), 4) <= room_low:
            offset = HEATING_TANK_COLD_ROOM_OFFSET
        else:
            offset = HEATING_TANK_WARM_ROOM_OFFSET
    else:
        offset = HEATING_TANK_SETPOINT_OFFSET

    return min(HEATING_TANK_HARD_CUTOFF, round(sp + offset, 4))


def requires_heating_system_for_settings(
    main_temp,
    temp_setpoint,
    room_temp=None,
    tolerance: float = TEMP_TOLERANCE,
    room_tolerance: float = ROOM_TEMP_TOLERANCE,
    heating_tank_temp=None,
) -> bool:
    """
    Determine whether the current/initial settings require heating tank warmup / heating:
    - If `heating_tank_temp` is provided and valid: returns True iff heating tank temp is below
      the tiered target `get_heating_tank_target_temp(temp_setpoint, main_temp, room_temp)`.
    - Otherwise (no heating_tank_temp provided):
      * If main tank is below `setpoint - 0.5C` (`main_temp < setpoint - 0.5`) -> True regardless of room temp.
      * If room temp is valid and colder than setpoint by >= 0.2C (`room_temp <= setpoint - 0.2`) -> True.
      * Otherwise -> False.
    """
    if temp_setpoint is None:
        return False
    try:
        sp = round(float(temp_setpoint), 4)
        tol = float(tolerance)
        rtol = float(room_tolerance)
    except (TypeError, ValueError):
        return False

    if heating_tank_temp is not None and not _is_invalid_temp_reading(heating_tank_temp):
        ht_target = get_heating_tank_target_temp(
            sp,
            main_temp=main_temp,
            room_temp=room_temp,
            main_tolerance=tol,
            room_tolerance=rtol,
        )
        return round(float(heating_tank_temp), 4) < ht_target

    low = round(sp - tol, 4)
    room_low = round(sp - rtol, 4)
    room_valid = not _is_invalid_temp_reading(room_temp)
    main_valid = not _is_invalid_temp_reading(main_temp)

    if main_valid and round(float(main_temp), 4) < low:
        return True
    if room_valid and round(float(room_temp), 4) <= room_low:
        return True
    return False


def set_main_temp_setpoint(setpoint: float):
    """
    Record a newly configured main tank temperature setpoint from the web app slider.
    Resets active thermal system mode and consecutive counters so room temp vs new setpoint
    re-evaluates whether heating or cooling system should operate.
    """
    global _last_main_temp_setpoint, _active_thermal_system, _active_temp_control_mode, _temp_regulation_focus
    global _temp_consecutive_high, _temp_consecutive_low
    global _room_consecutive_cold, _room_consecutive_warm
    try:
        val = round(float(setpoint), 4)
    except (TypeError, ValueError):
        return
    _last_main_temp_setpoint = val
    _active_thermal_system = None
    _active_temp_control_mode = None
    _temp_regulation_focus = None
    _temp_consecutive_high = 0
    _temp_consecutive_low = 0
    _room_consecutive_cold = 0
    _room_consecutive_warm = 0
    print(f"[CONTROL] Main tank setpoint updated -> {val:.2f}C (thermal system mode reset for re-evaluation)")


def applyHeatingTankControl(
    heating_tank_temp: float,
    main_temp_setpoint: float = None,
    consecutive_required: int = TEMP_CONSECUTIVE_REQUIRED,
    heating_enabled: bool = None,
    setpoint: float = None,
    main_temp: float = None,
    room_temp: float = None,
):
    """
    Immersion heater control logic:
    - No user-configured heating tank setpoint; tiered target derived from main tank setpoint,
      capped at 38.0C so the heating tank never exceeds 40.0C:
      * If main_temp < setpoint - 0.5C: maintain >= min(38.0C, setpoint + 6.0C) regardless of room temp.
      * If main_temp >= setpoint - 0.5C and room_temp <= setpoint - 0.2C: maintain >= min(38.0C, setpoint + 2.0C).
      * If main_temp >= setpoint - 0.5C and room_temp > setpoint - 0.2C (or unavailable): maintain >= min(38.0C, setpoint).
    - Disables the heater IMMEDIATELY if heating tank temperature reaches >= 38.0C.
    - Safety interlocks (always enforced):
      1. Heating valve must be CLOSED (`heatingValvePosition == 0`).
      2. Heating tank sensor must be valid (not in N/A safety lockout) and main tank sensor not in N/A lockout.
      3. Heating tank temperature must be < effective target for 3 consecutive readings to turn ON.
      4. Disables the heater immediately once heating tank temperature reaches >= effective target.
    """
    global _heating_tank_adjusting
    global _heating_tank_consecutive_low, _heating_tank_consecutive_optimal

    if maintenanceModeActive:
        return

    if _track_heating_tank_sensor_na(heating_tank_temp, consecutive_required=consecutive_required):
        _heating_tank_consecutive_low = 0
        _heating_tank_consecutive_optimal = 0
        _set_heater_relay(False)
        return

    if _main_temp_sensor_na_lockout:
        _heating_tank_consecutive_low = 0
        if heaterActive:
            print("[CONTROL][SAFETY] Main tank sensor N/A lockout active - disabling immersion heater")
        _set_heater_relay(False)
        return

    sp_source = main_temp_setpoint if main_temp_setpoint is not None else setpoint
    if sp_source is None:
        sp_source = _last_main_temp_setpoint if _last_main_temp_setpoint is not None else 26.0
    effective_cutoff = get_heating_tank_target_temp(
        sp_source,
        main_temp=main_temp,
        room_temp=room_temp,
    )

    temp_val = round(float(heating_tank_temp), 4)

    # Hard safety cutoff: never allow heating tank to exceed 40C -> disable immediately at >= 38C
    if temp_val >= HEATING_TANK_HARD_CUTOFF:
        _heating_tank_consecutive_low = 0
        _heating_tank_consecutive_optimal += 1
        if _heating_tank_adjusting:
            _heating_tank_adjusting = False
        if heaterActive:
            print(
                f"[CONTROL][SAFETY] Heating tank reached {temp_val}C (>= {HEATING_TANK_HARD_CUTOFF}C cutoff, "
                f"max {HEATING_TANK_MAX_SAFE_TEMP}C) - disabling immersion heater immediately"
            )
        _set_heater_relay(False)
        return

    if heating_enabled is not None and not bool(heating_enabled):
        _heating_tank_consecutive_low = 0
        if _heating_tank_adjusting:
            _heating_tank_adjusting = False
        if heaterActive:
            print("[CONTROL] Heating explicitly disabled - disabling immersion heater")
        _set_heater_relay(False)
        return

    # Heater can only enable when the heating valve is currently CLOSED
    _sync_valve_position_from_legacy_flag("heating")
    if heatingValvePosition != 0 or heatingValveOpen:
        _heating_tank_consecutive_low = 0
        if heaterActive:
            print("[CONTROL] Heating valve is OPEN - disabling immersion heater immediately")
        _set_heater_relay(False)
        return

    is_adjusting = bool(_heating_tank_adjusting)
    if temp_val < effective_cutoff:
        _heating_tank_consecutive_low += 1
        _heating_tank_consecutive_optimal = 0
        phase_label = " [adjusting]" if is_adjusting else ""
        if _heating_tank_consecutive_low >= consecutive_required or heaterActive:
            if not heaterActive:
                print(
                    f"[CONTROL] Heating tank temp LOW{phase_label} ({temp_val}C < {effective_cutoff}C, "
                    f"main setpoint {float(sp_source):.1f}C) "
                    f"[reading {_heating_tank_consecutive_low}/{consecutive_required}] - activating immersion heater"
                )
            _set_heater_relay(True)
        else:
            print(
                f"[CONTROL] Heating tank temp LOW{phase_label} ({temp_val}C < {effective_cutoff}C, "
                f"main setpoint {float(sp_source):.1f}C) "
                f"[reading {_heating_tank_consecutive_low}/{consecutive_required}] - "
                f"waiting for {consecutive_required} consecutive readings before activating heater"
            )
    else:
        _heating_tank_consecutive_low = 0
        _heating_tank_consecutive_optimal += 1
        if is_adjusting:
            _heating_tank_adjusting = False
        if heaterActive:
            print(
                f"[CONTROL] Heating tank temp AT/ABOVE target ({temp_val}C >= {effective_cutoff}C) "
                "- disabling immersion heater immediately"
            )
        _set_heater_relay(False)


def applyTemperatureControl(
    temperature: float,
    setpoint: float,
    tolerance: float = VALVE_ENABLE_TOLERANCE,
    secondary_temp: float = None,
    consecutive_required: int = TEMP_CONSECUTIVE_REQUIRED,
    room_temp: float = None,
    room_tolerance: float = ROOM_TEMP_TOLERANCE,
    cooling_stop_offset: float = TEMP_TOLERANCE,
):
    """
    Maintains main tank water temperature with continuous full-open circulation (no 90% closed state):
    - Peltier cooling modules: ALWAYS enabled during normal operation.
    - Mixer & Main valve: ALWAYS enabled during normal operation.
    - Room temp sensor (formerly mixing tank sensor) determines active thermal system:
      - Compares room_temp vs main tank setpoint with +-0.2C trigger point for 3 consecutive readings:
        * room_temp <= setpoint - 0.2 for 3 readings -> Heating System mode.
        * room_temp >= setpoint + 0.2 for 3 readings -> Cooling System mode.
        * If room_temp is unavailable or within +-0.2C of setpoint -> falls back to main tank temp vs setpoint (+-0.2C for 3 readings).
    - Valve operation (binary 0% closed or 100% open only; whichever valve is open runs 50s open / 90s refill cycles):
      - When Heating System mode is active:
        * If main tank temperature is below `setpoint + 0.2` (on mode entry `< setpoint + 0.2`, or during standby `<= setpoint - 0.2` for 3 readings):
          Heating valve OPENS (100%), cooling valve CLOSES (0%).
        * Once `setpoint + 0.2` is reached (`temperature >= setpoint + 0.2`):
          Switches to COOLING valve OPEN (100%) continuously, heating valve CLOSED (0%).
      - When Cooling System mode is active:
        * If main tank temperature is at/above `setpoint + 0.2` (on mode entry `>= setpoint + 0.2`, or during standby `>= setpoint + 0.2` for 3 readings):
          Cooling valve OPENS (100%), heating valve CLOSES (0%).
        * Once -0.5 from setpoint is reached (`temperature <= setpoint - 0.5`), or on mode entry while `< setpoint + 0.2`:
          Switches to HEATING valve OPEN (100%) continuously, cooling valve CLOSED (0%).
    """
    global last_temp_system, _temp_consecutive_high, _temp_consecutive_low
    global _room_consecutive_cold, _room_consecutive_warm
    global _active_thermal_system, _active_open_valve, _active_temp_control_mode
    global _temp_regulation_focus, _last_main_temp_setpoint

    if maintenanceModeActive:
        return

    # Mixer and Peltier cooling modules remain always enabled during normal operation
    if not mixerActive:
        mixer(True)
    if _peltiers_always_on and not peltiersActive:
        _set_peltiers_relay(True)

    if _track_main_temp_sensor_na(temperature, consecutive_required=consecutive_required):
        _temp_consecutive_high = 0
        _temp_consecutive_low = 0
        _room_consecutive_cold = 0
        _room_consecutive_warm = 0
        if _main_temp_sensor_na_lockout:
            with _pump_lock:
                _active_thermal_system = None
                _active_open_valve = None
                _active_temp_control_mode = None
                _temp_regulation_focus = None
                _stop_valve_cycle(mode=None, stop_refill=True)
                _set_heater_relay(False)
                heatingSystem(False)
                coolingSystem(False)
                setHeatingValvePosition(0)
                setCoolingValvePosition(0)
        return

    if setpoint is None:
        return

    temperature = float(temperature)
    temp_rounded = round(temperature, 4)
    setpoint_rounded = round(float(setpoint), 4)
    if _last_main_temp_setpoint is not None and setpoint_rounded != _last_main_temp_setpoint:
        _active_thermal_system = None
        _active_temp_control_mode = None
        _temp_regulation_focus = None
        _temp_consecutive_high = 0
        _temp_consecutive_low = 0
        _room_consecutive_cold = 0
        _room_consecutive_warm = 0
    _last_main_temp_setpoint = setpoint_rounded

    high = round(setpoint_rounded + float(tolerance), 4)
    low = round(setpoint_rounded - float(tolerance), 4)
    cooling_stop_low = round(setpoint_rounded - float(cooling_stop_offset), 4)
    room_high = round(setpoint_rounded + float(room_tolerance), 4)
    room_low = round(setpoint_rounded - float(room_tolerance), 4)

    # Resolve room temperature reading (formerly secondary/mixing tank sensor)
    resolved_room = room_temp if room_temp is not None else secondary_temp
    if resolved_room is None:
        resolved_room = read_room_temp_sensor()
    if _is_invalid_temp_reading(resolved_room):
        resolved_room = None
    else:
        resolved_room = round(float(resolved_room), 4)

    # Ensure main valve is always open for constant circulation
    if not mainValveOpen:
        mainValve(True)

    _sync_valve_position_from_legacy_flag("heating")
    _sync_valve_position_from_legacy_flag("cooling")

    # Step 1: Determine whether Heating System or Cooling System mode should be active
    prev_system = _active_thermal_system
    mode_just_activated = False

    if resolved_room is not None and resolved_room <= room_low:
        _room_consecutive_cold += 1
        _room_consecutive_warm = 0
        if _room_consecutive_cold >= consecutive_required:
            if _active_thermal_system != "heating":
                mode_just_activated = True
            _active_thermal_system = "heating"
            _temp_regulation_focus = "heating"
        else:
            print(
                f"[CONTROL] Room temp COLDER than setpoint ({resolved_room}C <= {room_low}C) "
                f"[reading {_room_consecutive_cold}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings"
            )
    elif resolved_room is not None and resolved_room >= room_high:
        _room_consecutive_warm += 1
        _room_consecutive_cold = 0
        if _room_consecutive_warm >= consecutive_required:
            if _active_thermal_system != "cooling":
                mode_just_activated = True
            _active_thermal_system = "cooling"
            _temp_regulation_focus = "cooling"
        else:
            print(
                f"[CONTROL] Room temp WARMER than setpoint ({resolved_room}C >= {room_high}C) "
                f"[reading {_room_consecutive_warm}/{consecutive_required}] - waiting for {consecutive_required} consecutive readings"
            )
    else:
        # Room temp is unavailable or within +-0.2C of setpoint -> fall back to main tank temp vs setpoint (+-0.5C)
        _room_consecutive_cold = 0
        _room_consecutive_warm = 0
        if temp_rounded <= low and _active_thermal_system != "heating":
            _temp_consecutive_low += 1
            _temp_consecutive_high = 0
            if _temp_consecutive_low >= consecutive_required:
                _active_thermal_system = "heating"
                _temp_regulation_focus = "heating"
                mode_just_activated = True
        elif temp_rounded >= high and _active_thermal_system != "cooling":
            _temp_consecutive_high += 1
            _temp_consecutive_low = 0
            if _temp_consecutive_high >= consecutive_required:
                _active_thermal_system = "cooling"
                _temp_regulation_focus = "cooling"
                mode_just_activated = True
        elif _active_thermal_system is None:
            _temp_consecutive_high = 0
            _temp_consecutive_low = 0

    if _active_thermal_system is None:
        # Still debouncing initial mode or both room temp and main tank are within neutral bounds.
        # Keep continuous full-open circulation if both valves are closed (default cooling valve open).
        if heatingValvePosition == 0 and coolingValvePosition == 0 and _valve_refill_active is None:
            _set_active_open_valve("cooling")
        return

    if mode_just_activated and prev_system != _active_thermal_system:
        _temp_consecutive_high = 0
        _temp_consecutive_low = 0
        _active_temp_control_mode = None
        print(
            f"[CONTROL] Active thermal system switched -> {_active_thermal_system.upper()} "
            f"(room={resolved_room}C, main={temperature}C, setpoint={setpoint}C)"
        )

    # Step 2: Execute valve switching for the active thermal system (no 90% state)
    if _active_thermal_system == "heating":
        last_temp_system = "heating"
        heatingSystem(True)
        coolingSystem(False)

        if _active_temp_control_mode is None:
            # First entry into heating mode: keep heating valve open until main tank reaches setpoint + tolerance (+0.2C);
            # only trigger cooling valve once temperature >= setpoint + tolerance.
            if temp_rounded < high:
                _active_temp_control_mode = "heating"
                _set_active_open_valve("heating")
                print(
                    f"[CONTROL] Heating mode active & main tank below cooling trigger ({temperature}C < {high}C) "
                    "- heating valve OPEN (100%), cooling valve CLOSED (0%)"
                )
            else:
                _active_temp_control_mode = "heating_standby"
                _set_active_open_valve("cooling")
                print(
                    f"[CONTROL] Heating mode active & cooling trigger reached ({temperature}C >= {high}C) "
                    "- switching to cooling valve OPEN (100%) continuously, heating valve CLOSED (0%)"
                )
        elif _active_temp_control_mode == "heating":
            if temp_rounded >= high:
                # Setpoint + tolerance (+0.2C) reached -> switch continuously to cooling valve (100%), close heating valve (0%)
                _temp_consecutive_low = 0
                _active_temp_control_mode = "heating_standby"
                _set_active_open_valve("cooling")
                print(
                    f"[CONTROL] Heating mode cooling trigger reached ({temperature}C >= {high}C) "
                    "- switching to cooling valve OPEN (100%) continuously, heating valve CLOSED (0%)"
                )
            else:
                _set_active_open_valve("heating")
        else:
            # _active_temp_control_mode == "heating_standby" (cooling valve open continuously)
            if temp_rounded <= low:
                _temp_consecutive_low += 1
                _temp_consecutive_high = 0
                if _temp_consecutive_low >= consecutive_required:
                    _active_temp_control_mode = "heating"
                    _set_active_open_valve("heating")
                    print(
                        f"[CONTROL] Heating mode tank temp LOW ({temperature}C <= {low}C) "
                        f"[reading {_temp_consecutive_low}/{consecutive_required}] "
                        "- switching to heating valve OPEN (100%), cooling valve CLOSED (0%)"
                    )
                else:
                    _set_active_open_valve("cooling")
                    print(
                        f"[CONTROL] Heating mode tank temp LOW ({temperature}C <= {low}C) "
                        f"[reading {_temp_consecutive_low}/{consecutive_required}] - waiting before opening heating valve"
                    )
            else:
                _temp_consecutive_low = 0
                _set_active_open_valve("cooling")

    elif _active_thermal_system == "cooling":
        last_temp_system = "cooling"
        heatingSystem(False)
        coolingSystem(True)

        if _active_temp_control_mode is None:
            # First entry into cooling mode: only trigger cooling valve once main tank reaches >= setpoint + tolerance (+0.2C);
            # while below that threshold, stay in cooling_standby (heating valve open, heater OFF) until >= setpoint + tolerance.
            if temp_rounded >= high:
                _active_temp_control_mode = "cooling"
                _set_active_open_valve("cooling")
                print(
                    f"[CONTROL] Cooling mode active & main tank at/above cooling trigger ({temperature}C >= {high}C) "
                    "- cooling valve OPEN (100%), heating valve CLOSED (0%)"
                )
            else:
                _active_temp_control_mode = "cooling_standby"
                _set_active_open_valve("heating")
                print(
                    f"[CONTROL] Cooling mode active & main tank below cooling trigger ({temperature}C < {high}C) "
                    f"- holding heating valve OPEN (100%) until >= {high}C, cooling valve CLOSED (0%)"
                )
        elif _active_temp_control_mode == "cooling":
            if temp_rounded <= cooling_stop_low:
                # -0.5 from setpoint reached -> switch continuously to heating valve (100%), close cooling valve (0%)
                _temp_consecutive_high = 0
                _active_temp_control_mode = "cooling_standby"
                _set_active_open_valve("heating")
                print(
                    f"[CONTROL] Cooling mode -0.5C threshold reached ({temperature}C <= {cooling_stop_low}C) "
                    "- switching to heating valve OPEN (100%) continuously, cooling valve CLOSED (0%)"
                )
            else:
                _set_active_open_valve("cooling")
        else:
            # _active_temp_control_mode == "cooling_standby" (heating valve open continuously, heater OFF)
            if temp_rounded >= high:
                _temp_consecutive_high += 1
                _temp_consecutive_low = 0
                if _temp_consecutive_high >= consecutive_required:
                    _active_temp_control_mode = "cooling"
                    _set_active_open_valve("cooling")
                    print(
                        f"[CONTROL] Cooling mode tank temp HIGH ({temperature}C >= {high}C) "
                        f"[reading {_temp_consecutive_high}/{consecutive_required}] "
                        "- switching to cooling valve OPEN (100%), heating valve CLOSED (0%)"
                    )
                else:
                    _set_active_open_valve("heating")
                    print(
                        f"[CONTROL] Cooling mode tank temp HIGH ({temperature}C >= {high}C) "
                        f"[reading {_temp_consecutive_high}/{consecutive_required}] - waiting before opening cooling valve"
                    )
            else:
                _temp_consecutive_high = 0
                _set_active_open_valve("heating")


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
    1. Ensure both heating and cooling pumps are OFF.
    2. Keep mixer enabled and all 8 Peltier cooling modules always ON.
    3. Only enter STARTUP_PHASE_HEATING_TANK_ADJUST (valves closed while immersion heater warms
       heating tank up to min(38C, main_setpoint + 6C)) if the initial settings require the
       heating system to be activated. Otherwise skip directly to STARTUP_PHASE_MAIN_ADJUST.
    4. Once main tank temperature and dissolved oxygen reach setpoints, transition to
       STARTUP_PHASE_RUNNING.
    """
    global startupPhase, _startup_heating_tank_ready, _startup_main_temp_ready, _startup_do_ready
    global _peltiers_always_on, _heating_tank_adjusting, _last_main_temp_setpoint

    initial_reading = None
    initial_targets = None

    def _load_initial_context():
        nonlocal initial_reading, initial_targets
        try:
            from app.models import get_control_settings, get_latest_reading
            initial_targets = get_control_settings()
            initial_reading = get_latest_reading()
        except Exception:
            pass

    if app is not None:
        try:
            with app.app_context():
                _load_initial_context()
        except Exception:
            pass
    else:
        _load_initial_context()

    with _pump_lock:
        reset_temperature_control_state(preserve_valve_positions=True)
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

        # Ensure all 8 cooling peltiers are ON
        _set_peltiers_relay(True)

        main_sp = None
        if initial_targets and initial_targets.get("temperature_setpoint") is not None:
            try:
                main_sp = float(initial_targets["temperature_setpoint"])
                _last_main_temp_setpoint = round(main_sp, 4)
            except (TypeError, ValueError):
                main_sp = None

        needs_heating_adjust = True
        if initial_reading is not None and main_sp is not None:
            init_main = initial_reading.get("temperature")
            init_room = initial_reading.get("room_temperature")
            if init_room is None:
                init_room = initial_reading.get("mixing_temperature")
            init_ht = initial_reading.get("heating_tank_temperature")
            ht_target = get_heating_tank_target_temp(
                main_sp,
                main_temp=init_main,
                room_temp=init_room,
            )
            if not _is_invalid_temp_reading(init_ht) and round(float(init_ht), 4) >= ht_target:
                needs_heating_adjust = False

        if needs_heating_adjust:
            # Keep both heating and cooling valves closed during heating tank warmup
            setHeatingValvePosition(0)
            setCoolingValvePosition(0)
            _heating_tank_adjusting = True
            startupPhase = STARTUP_PHASE_HEATING_TANK_ADJUST
            _startup_heating_tank_ready = False
        else:
            _heating_tank_adjusting = False
            startupPhase = STARTUP_PHASE_MAIN_ADJUST
            _startup_heating_tank_ready = True

        _startup_main_temp_ready = False
        _startup_do_ready = False

        try:
            import app.api.routes as api_routes
            api_routes.reset_adjusting_state_for_startup(
                reading=initial_reading,
                targets=initial_targets,
            )
        except Exception:
            pass

        if needs_heating_adjust:
            print(
                "[STARTUP] Initial startup begun - heating & cooling valves closed (0%), pumps OFF, "
                "cooling system (8 peltiers) always ON. Waiting for heating tank warmup before opening valves."
            )
        else:
            print(
                "[STARTUP] Initial startup begun - initial settings do not require heating tank warmup; "
                "skipping heating tank adjusting phase and entering main adjustment with peltiers always ON."
            )


def run_automated_control_cycle(
    temperature: float,
    temp_setpoint: float,
    secondary_temp: float = None,
    heating_tank_temp: float = None,
    heating_tank_setpoint: float = None,
    do_level: float = None,
    do_setpoint: float = None,
    room_temp: float = None,
):
    """
    Unified control tick called by the main sensor loop:
    - Peltier cooling modules remain ALWAYS enabled during normal operation.
    - During STARTUP_PHASE_HEATING_TANK_ADJUST: only holds valves CLOSED (0%) while warming up
      the heating tank if initial settings actually require the heating system to be activated
      and heating_tank_temp < min(38C, temp_setpoint + 6C). Otherwise skips immediately to
      STARTUP_PHASE_MAIN_ADJUST.
    - During STARTUP_PHASE_MAIN_ADJUST and STARTUP_PHASE_RUNNING:
      1. Runs applyTemperatureControl (room temp vs main setpoint, binary 0%/100% valve switching,
         50s open / 90s refill cycles).
      2. Runs applyHeatingTankControl (immersion heater enabled only when heating system active,
         heating valve closed, heating_tank_temp < min(38C, temp_setpoint + 6C) for 3 readings,
         immediate shutoff at >= 38C).
      3. Runs applyDissolvedOxygenControl.
    """
    global startupPhase, _startup_heating_tank_ready, _startup_main_temp_ready, _startup_do_ready
    global _heating_tank_adjusting, _active_thermal_system, _temp_regulation_focus

    if maintenanceModeActive:
        return

    # Ensure mixer and Peltier cooling modules remain always enabled throughout normal operation
    if not mixerActive:
        mixer(True)
    if _peltiers_always_on and not peltiersActive:
        _set_peltiers_relay(True)

    resolved_room = room_temp if room_temp is not None else secondary_temp

    if startupPhase == STARTUP_PHASE_HEATING_TANK_ADJUST:
        ht_target = (
            get_heating_tank_target_temp(
                temp_setpoint,
                main_temp=temperature,
                room_temp=resolved_room,
            )
            if temp_setpoint is not None
            else HEATING_TANK_HARD_CUTOFF
        )

        if temp_setpoint is None:
            _heating_tank_adjusting = False
            _startup_heating_tank_ready = True
            startupPhase = STARTUP_PHASE_MAIN_ADJUST
            try:
                import app.api.routes as api_routes
                api_routes.SETPOINT_ADJUSTING["heating_tank_temperature"] = False
                api_routes.IS_SYSTEM_START["heating_tank_temperature"] = False
                api_routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["heating_tank_temperature"] = 0
            except Exception:
                pass
        elif (
            not heaterActive
            and _heating_tank_consecutive_low == 0
            and _heating_tank_consecutive_optimal == 0
            and not _is_invalid_temp_reading(heating_tank_temp)
            and round(float(heating_tank_temp), 4) >= ht_target
        ):
            _heating_tank_adjusting = False
            _startup_heating_tank_ready = True
            startupPhase = STARTUP_PHASE_MAIN_ADJUST
            try:
                import app.api.routes as api_routes
                api_routes.SETPOINT_ADJUSTING["heating_tank_temperature"] = False
                api_routes.IS_SYSTEM_START["heating_tank_temperature"] = False
                api_routes.SETPOINT_ADJUSTING_OPTIMAL_STREAK["heating_tank_temperature"] = 0
            except Exception:
                pass
            print(
                f"[STARTUP] Heating tank temp ({heating_tank_temp}C) already at/above target "
                f"({ht_target}C) at startup - skipping heating tank adjusting phase"
            )
        else:
            # Heating tank needs warmup to reach tiered target -> keep both valves CLOSED (0%)
            setHeatingValvePosition(0)
            setCoolingValvePosition(0)

            _track_main_temp_sensor_na(temperature)
            applyHeatingTankControl(
                heating_tank_temp,
                main_temp_setpoint=temp_setpoint,
                heating_enabled=True,
                main_temp=temperature,
                room_temp=resolved_room,
            )

            # Allow DO adjustment in parallel while waiting for heating tank warmup
            if do_level is not None and do_setpoint is not None:
                applyDissolvedOxygenControl(do_level, do_setpoint)
                if abs(round(float(do_level) - float(do_setpoint), 4)) <= DO_TOLERANCE:
                    _startup_do_ready = True

            # Heating tank warmup finishes once 3 consecutive readings reach >= ht_target (and heater off)
            if (
                not _is_invalid_temp_reading(heating_tank_temp)
                and _heating_tank_consecutive_optimal >= TEMP_CONSECUTIVE_REQUIRED
                and not _heating_tank_adjusting
            ):
                _startup_heating_tank_ready = True
                startupPhase = STARTUP_PHASE_MAIN_ADJUST
                print(
                    f"[STARTUP] Heating tank reached target ({heating_tank_temp}C >= {ht_target}C "
                    f"for {TEMP_CONSECUTIVE_REQUIRED} consecutive readings) - valves now permitted to adjust main tank"
                )
            return

    if startupPhase == STARTUP_PHASE_MAIN_ADJUST:
        if temp_setpoint is not None or _is_invalid_temp_reading(temperature):
            applyTemperatureControl(temperature, temp_setpoint, room_temp=resolved_room)
        applyHeatingTankControl(
            heating_tank_temp,
            main_temp_setpoint=temp_setpoint,
            main_temp=temperature,
            room_temp=resolved_room,
        )
        if do_level is not None and do_setpoint is not None:
            applyDissolvedOxygenControl(do_level, do_setpoint)

        # Check main tank temperature readiness
        if not _is_invalid_temp_reading(temperature) and temp_setpoint is not None:
            temp_val = round(float(temperature), 4)
            sp_val = round(float(temp_setpoint), 4)
            valve_high = round(sp_val + VALVE_ENABLE_TOLERANCE, 4)
            valve_low = round(sp_val - VALVE_ENABLE_TOLERANCE, 4)
            cooling_stop_low = round(sp_val - TEMP_TOLERANCE, 4)
            if _active_thermal_system == "heating":
                if temp_val >= sp_val:
                    _startup_main_temp_ready = True
            elif _active_thermal_system == "cooling":
                if temp_val <= cooling_stop_low or _active_temp_control_mode == "cooling_standby":
                    _startup_main_temp_ready = True
            elif valve_low < temp_val < valve_high:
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
    if temp_setpoint is not None or _is_invalid_temp_reading(temperature):
        applyTemperatureControl(temperature, temp_setpoint, room_temp=resolved_room)
    applyHeatingTankControl(
        heating_tank_temp,
        main_temp_setpoint=temp_setpoint,
        main_temp=temperature,
        room_temp=resolved_room,
    )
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
        print(f"[RPI] DS18B20 Room temp sensor found: {_temp_secondary_device_file}")
    else:
        _temp_secondary_device_file = None
        print("[RPI] DS18B20 Room temp sensor not found - Room temperature will report N/A")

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


def read_room_temp_sensor():
    """
    Read temperature (C) from the Room Temp DS18B20 1-Wire sensor (formerly mixing tank sensor).
    Returns a float on RPi when the sensor is present and valid,
    or None otherwise. Rejects invalid 85.0C reading.
    """
    if not isRpiPresent:
        print("[DUMMY] Room temperature sensor read - using simulated value")
        return None
    device_file = _temp_secondary_device_file or _refresh_ds18b20_device_file("secondary")
    if device_file is None:
        print("[RPI] Room temp DS18B20 sensor not detected")
        return None
    try:
        val = _parse_ds18b20(device_file, "room_temp")
        if val is not None and abs(val - 85.0) < 0.01:
            print("[RPI] Room temp DS18B20 rejected invalid 85.0C reading")
            return None
        return val
    except Exception as e:
        print(f"[RPI] Room temp DS18B20 read failed ({e})")
        return None


# Backward-compatible alias for code/tests referencing the former name
read_secondary_temp_sensor = read_room_temp_sensor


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
    moves = _compute_water_valve_moves("heating", current_pos, target_pos)
    if not moves:
        _maintenance_components["heating_valve"] = target_pos
        return
    for from_pos, to_pos, direction, steps in moves:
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
    try:
        from app.models import save_motor_state
        save_motor_state("heating_valve", _encode_water_valve_db_state(target_pos))
    except Exception:
        pass


def _apply_maintenance_cooling_valve(target_percent):
    target_pos = _validate_water_valve_position(target_percent)
    current_pos = int(_maintenance_components.get("cooling_valve", 100))
    moves = _compute_water_valve_moves("cooling", current_pos, target_pos)
    if not moves:
        _maintenance_components["cooling_valve"] = target_pos
        return
    for from_pos, to_pos, direction, steps in moves:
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
    try:
        from app.models import save_motor_state
        save_motor_state("cooling_valve", _encode_water_valve_db_state(target_pos))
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
            "heatingPumpActive": bool(heatingPumpActive),
            "coolingPumpActive": bool(coolingPumpActive),
            "mixerActive": bool(mixerActive),
            "mixingFanActive": bool(mixingFanActive),
            "dosvcounter": int(_dosvcounter),
            "doSolenoidValveOpen": bool(doSolenoidValveOpen),
            "doBleedValvePercent": float(doBleedValvePercent),
            "aeratorFanActive": bool(aeratorFanActive),
            "last_temp_system": last_temp_system,
            "_active_thermal_system": _active_thermal_system,
            "_active_open_valve": _active_open_valve,
            "_active_temp_control_mode": _active_temp_control_mode,
            "_temp_regulation_focus": _temp_regulation_focus,
            "_last_main_temp_setpoint": _last_main_temp_setpoint,
            "_heating_tank_adjusting": bool(_heating_tank_adjusting),
            "paused_valve_open_target": paused_valve_open_target,
            "paused_valve_open_remaining": paused_valve_open_remaining,
            "paused_valve_refill_target": paused_valve_refill_target,
            "paused_valve_refill_remaining": paused_valve_refill_remaining,
        }

        _maintenance_components.clear()
        _maintenance_components.update(normal_components)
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
    global _last_synced_heating_valve_open, _last_synced_cooling_valve_open
    global heatingPumpActive, coolingPumpActive, mixerActive, mixingFanActive
    global _dosvcounter, doSolenoidValveOpen, doBleedValvePercent, aeratorFanActive, aeratorCoolerFanActive
    global last_temp_system, _active_thermal_system, _active_open_valve
    global _active_temp_control_mode, _temp_regulation_focus, _last_main_temp_setpoint
    global _heating_tank_adjusting
    global _valve_refill_timer, _valve_refill_active, _valve_refill_deadline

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

        # 2. Revert heater relay (force OFF if heating tank sensor N/A lockout is active or heating valve is open)
        target_heater = False if (_heating_tank_sensor_na_lockout or target_heat_valve != 0) else saved["heater"]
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
        _peltiers_always_on = snapshot.get("_peltiers_always_on", True)
        heaterActive = False if (_heating_tank_sensor_na_lockout or target_heat_valve != 0) else snapshot.get("heaterActive", saved["heater"])

        heatingValvePosition = int(target_heat_valve)
        coolingValvePosition = int(target_cool_valve)
        heatingValveOpen = (heatingValvePosition == 100)
        coolingValveOpen = (coolingValvePosition == 100)
        _last_synced_heating_valve_open = heatingValveOpen
        _last_synced_cooling_valve_open = coolingValveOpen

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
        _active_thermal_system = snapshot.get("_active_thermal_system", _active_thermal_system)
        _active_open_valve = snapshot.get("_active_open_valve", _active_open_valve)
        _active_temp_control_mode = snapshot.get("_active_temp_control_mode", _active_temp_control_mode)
        _temp_regulation_focus = snapshot.get("_temp_regulation_focus", _temp_regulation_focus)
        _last_main_temp_setpoint = snapshot.get("_last_main_temp_setpoint", _last_main_temp_setpoint)
        _heating_tank_adjusting = snapshot.get("_heating_tank_adjusting", False)

        paused_open_target = snapshot.get("paused_valve_open_target")
        paused_open_rem = snapshot.get("paused_valve_open_remaining")
        paused_refill_target = snapshot.get("paused_valve_refill_target")
        paused_refill_rem = snapshot.get("paused_valve_refill_remaining")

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

        # 8. Resume any paused valve-open or tank-refill timers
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
                )

        print("[MAINTENANCE] Exited maintenance mode - all component states reverted to normal operation")
        _emit_thermal_status_update()
        return get_maintenance_state()


def set_maintenance_component(component: str, state) -> dict:
    """
    Manually control an individual hardware component while in maintenance mode.
    Supported components:
      - 'heater'             : ON (True) / OFF (False)
      - 'heating_valve'      : discrete position percentage (0 or 100)
      - 'cooling_valve'      : discrete position percentage (0 or 100)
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
    global _heating_tank_adjusting
    global pigpio_pi, ledPwm, mosfet, maintenanceModeActive, _maintenance_snapshot
    global _startup_maintenance_pending, _startup_app_ref, _system_startup_initialized
    global _peltiers_always_on, startupPhase, _active_thermal_system, _active_open_valve
    global _active_temp_control_mode, _temp_regulation_focus, _last_main_temp_setpoint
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
    _active_thermal_system = None
    _active_open_valve = None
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
