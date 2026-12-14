import math
import random
from datetime import datetime, timezone

from app.models import (
    create_sensor_reading,
    get_latest_reading,
    get_control_settings,
    get_latest_calibration,
)
from app.api.piUtils import (
    applyTemperatureControl,
    applyHeatingTankControl,
    applyDissolvedOxygenControl,
    run_automated_control_cycle,
    get_heating_tank_target_temp,
    is_maintenance_mode,
    get_thermal_indicator_state,
    read_temp_sensor,
    read_room_temp_sensor,
    read_secondary_temp_sensor,
    read_heating_tank_temp_sensor,
    isRpiPresent,
)
from app.api.routes import CONTROL_STATE, update_adjusting_state_for_reading

current_temp = None
current_heating_tank_temp = None
current_do_voltage = None
current_ph_voltage = None
current_sal_voltage = None


def _is_valid_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def generate_sensor_reading():
    global current_temp, current_heating_tank_temp, current_do_voltage, current_ph_voltage, current_sal_voltage

    # Read target settings from database
    targets = get_control_settings()
    try:
        target_temp = float(targets.get("temperature_setpoint", 26.0))
    except (TypeError, ValueError):
        target_temp = 26.0

    try:
        target_do = float(targets.get("dissolved_oxygen_setpoint", 7.2))
    except (TypeError, ValueError):
        target_do = 7.2

    # 1. Main Tank Temperature (Digital DS18B20, raw value in °C)
    sensor_temp = read_temp_sensor()
    if sensor_temp is not None:
        if not _is_valid_number(sensor_temp) or abs(float(sensor_temp) - 85.0) < 0.01:
            print("[WARN] Main tank sensor returned invalid 85.0C power-on reading - reporting N/A")
            raw_temp = None
        else:
            raw_temp = float(sensor_temp)
            current_temp = raw_temp
    elif isRpiPresent:
        # Running on Raspberry Pi hardware: sensor not detected -> report None (N/A on gauge)
        raw_temp = None
    else:
        if current_temp is None:
            latest = get_latest_reading()
            if (
                latest
                and _is_valid_number(latest.get("raw_temperature"))
                and abs(latest["raw_temperature"] - 85.0) >= 0.01
            ):
                current_temp = float(latest["raw_temperature"])
            elif (
                latest
                and _is_valid_number(latest.get("temperature"))
                and abs(latest["temperature"] - 85.0) >= 0.01
            ):
                current_temp = float(latest["temperature"])
            else:
                current_temp = 26.0

        # Move simulated temperature toward target_temp setpoint
        temp_diff = target_temp - current_temp
        if abs(temp_diff) > 0.01:
            step = 0.15 if temp_diff > 0 else -0.15
            if abs(temp_diff) < 0.15:
                current_temp = target_temp
            else:
                current_temp += step
        current_temp += random.uniform(-0.05, 0.05)
        raw_temp = round(current_temp, 2)

    # 2. Room Temperature (formerly Mixing Tank DS18B20, raw value in °C)
    room_sensor_temp = read_room_temp_sensor()
    if room_sensor_temp is not None:
        if not _is_valid_number(room_sensor_temp) or abs(float(room_sensor_temp) - 85.0) < 0.01:
            raw_room_temp = None
        else:
            raw_room_temp = float(room_sensor_temp)
    elif isRpiPresent:
        raw_room_temp = None
    else:
        raw_room_temp = round(26.0 + random.uniform(-0.08, 0.08), 2)

    # 2b. Heating Tank Temperature (Digital DS18B20, raw value in °C)
    target_heating_tank_temp = get_heating_tank_target_temp(
        target_temp,
        main_temp=raw_temp,
        room_temp=raw_room_temp,
    )
    heating_sensor_temp = read_heating_tank_temp_sensor()
    if heating_sensor_temp is not None:
        if not _is_valid_number(heating_sensor_temp) or abs(float(heating_sensor_temp) - 85.0) < 0.01:
            print("[WARN] Heating tank sensor returned invalid 85.0C power-on reading - reporting N/A")
            raw_heating_tank_temp = None
        else:
            raw_heating_tank_temp = float(heating_sensor_temp)
            current_heating_tank_temp = raw_heating_tank_temp
    elif isRpiPresent:
        # Running on Raspberry Pi hardware: heating tank sensor not detected -> report None (N/A on gauge)
        raw_heating_tank_temp = None
    else:
        if current_heating_tank_temp is None:
            current_heating_tank_temp = target_heating_tank_temp
        ht_diff = target_heating_tank_temp - current_heating_tank_temp
        if abs(ht_diff) > 0.01:
            ht_step = 0.25 if ht_diff > 0 else -0.25
            if abs(ht_diff) < 0.25:
                current_heating_tank_temp = target_heating_tank_temp
            else:
                current_heating_tank_temp += ht_step
        current_heating_tank_temp += random.uniform(-0.05, 0.05)
        raw_heating_tank_temp = round(current_heating_tank_temp, 2)

    # 3. Dissolved Oxygen (Analog ADS1115 Channel 2, raw value in V)
    raw_do = None
    if isRpiPresent:
        try:
            from app.services.do_sensor import DOSensorService
            do_sensor = DOSensorService()
            val = do_sensor.read_raw_voltage() if hasattr(do_sensor, "read_raw_voltage") else None
            if _is_valid_number(val):
                raw_do = float(val)
            elif hasattr(do_sensor, "read_do"):
                do_val = do_sensor.read_do()
                if _is_valid_number(do_val):
                    raw_do = float(do_val)
        except Exception:
            raw_do = None

    if raw_do is not None:
        current_do_voltage = raw_do
    elif not isRpiPresent:
        # Compute target voltage for simulated DO target based on latest calibration (PC simulation only)
        try:
            do_cal = get_latest_calibration("do")
            m, b = float(do_cal["slope"]), float(do_cal["offset"])
            target_v = (target_do - b) / m if abs(m) > 1e-4 else 1.162
        except Exception:
            target_v = 1.162

        if current_do_voltage is None:
            latest = get_latest_reading()
            if latest and _is_valid_number(latest.get("raw_dissolved_oxygen")):
                current_do_voltage = float(latest["raw_dissolved_oxygen"])
            else:
                current_do_voltage = target_v

        try:
            v_diff = float(target_v) - float(current_do_voltage)
            if abs(v_diff) > 0.002:
                step = 0.015 if v_diff > 0 else -0.015
                if abs(v_diff) < 0.015:
                    current_do_voltage = target_v
                else:
                    current_do_voltage += step
            current_do_voltage += random.uniform(-0.004, 0.004)
            raw_do = round(float(current_do_voltage), 4)
        except Exception:
            current_do_voltage = 1.162
            raw_do = 1.162

    # 4. Salinity / EC (Analog ADS1115 Channel 1, raw value in V)
    raw_sal = None
    if isRpiPresent:
        try:
            from app.services.salinity_sensor import SalinitySensorService
            sal_sensor = SalinitySensorService()
            val = sal_sensor.read_raw_voltage() if hasattr(sal_sensor, "read_raw_voltage") else None
            if _is_valid_number(val):
                raw_sal = float(val)
            elif hasattr(sal_sensor, "read_salinity"):
                sal_val = sal_sensor.read_salinity()
                if _is_valid_number(sal_val):
                    raw_sal = float(sal_val)
        except Exception:
            raw_sal = None

    if raw_sal is not None:
        current_sal_voltage = raw_sal
    elif not isRpiPresent:
        if current_sal_voltage is None:
            latest = get_latest_reading()
            if latest and _is_valid_number(latest.get("raw_salinity")):
                current_sal_voltage = float(latest["raw_salinity"])
            else:
                current_sal_voltage = 0.852  # ~32.6 ppt under standard slope

        current_sal_voltage += random.uniform(-0.005, 0.005)
        # Keep simulated voltage in reasonable range (0.75 - 0.95V)
        current_sal_voltage = max(0.75, min(0.95, current_sal_voltage))
        raw_sal = round(current_sal_voltage, 4)

    # 5. pH (Analog ADS1115 Channel 0, raw value in V)
    raw_ph = None
    if isRpiPresent:
        try:
            from app.services.ph_sensor import PHSensorService
            ph_sensor = PHSensorService()
            val = ph_sensor.read_raw_voltage() if hasattr(ph_sensor, "read_raw_voltage") else None
            if _is_valid_number(val):
                raw_ph = float(val)
            elif hasattr(ph_sensor, "read_ph"):
                ph_val = ph_sensor.read_ph()
                if _is_valid_number(ph_val):
                    raw_ph = float(ph_val)
        except Exception:
            raw_ph = None

    if raw_ph is not None:
        current_ph_voltage = raw_ph
    elif not isRpiPresent:
        if current_ph_voltage is None:
            latest = get_latest_reading()
            if latest and _is_valid_number(latest.get("raw_ph")):
                current_ph_voltage = float(latest["raw_ph"])
            else:
                current_ph_voltage = 1.605  # ~7.00 pH under default calibration

        current_ph_voltage += random.uniform(-0.004, 0.004)
        current_ph_voltage = max(1.45, min(1.65, current_ph_voltage))
        raw_ph = round(current_ph_voltage, 4)

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # Raw sensor readings (None when sensor is not detected or invalid):
        "temperature": raw_temp,
        "dissolved_oxygen": raw_do,
        "salinity": raw_sal,
        "ph": raw_ph,
        "room_temperature": raw_room_temp,
        "mixing_temperature": raw_room_temp,
        "heating_tank_temperature": raw_heating_tank_temp,
        # Per-sensor detection status:
        "sensor_status": {
            "temperature": raw_temp is not None,
            "dissolved_oxygen": raw_do is not None,
            "salinity": raw_sal is not None,
            "ph": raw_ph is not None,
            "room_temperature": raw_room_temp is not None,
            "mixing_temperature": raw_room_temp is not None,
            "heating_tank_temperature": raw_heating_tank_temp is not None,
        },
        # Explicit raw keys:
        "raw_temperature": raw_temp,
        "raw_dissolved_oxygen": raw_do,
        "raw_salinity": raw_sal,
        "raw_ph": raw_ph,
        "raw_room_temperature": raw_room_temp,
        "raw_mixing_temperature": raw_room_temp,
        "raw_heating_tank_temperature": raw_heating_tank_temp,
    }


def start_sensor_simulator(socketio, app):
    interval = app.config["SENSOR_INTERVAL_SECONDS"]
    with app.app_context():
        while True:
            # create_sensor_reading stores raw values into raw_sensor_readings
            # and applies the latest calibration equations to return calibrated values
            raw_reading = generate_sensor_reading()
            reading = create_sensor_reading(raw_reading)
            heating_tank_temp = reading.get("heating_tank_temperature")
            if heating_tank_temp is None and raw_reading.get("heating_tank_temperature") is not None:
                heating_tank_temp = raw_reading.get("heating_tank_temperature")
                reading["heating_tank_temperature"] = heating_tank_temp
            # Keep CONTROL_STATE sliders updated for any other parts of the app
            targets = get_control_settings()
            for key, val in targets.items():
                CONTROL_STATE["sliders"][key] = val

            thermal_state = get_thermal_indicator_state()
            reading["heater_on"] = thermal_state["heater_on"]
            reading["cooler_on"] = thermal_state["cooler_on"]
            reading["thermal_status"] = thermal_state
            socketio.emit("sensor_update", reading)

            room_temp = reading.get("room_temperature")
            if room_temp is None:
                room_temp = reading.get("mixing_temperature")
            if room_temp is None and not isRpiPresent:
                room_temp = read_room_temp_sensor()
            # Automated controls & startup adjustment sequence only run in normal mode (paused during maintenance mode):
            if not is_maintenance_mode():
                run_automated_control_cycle(
                    temperature=reading["temperature"],
                    temp_setpoint=targets.get("temperature_setpoint", 26.0),
                    room_temp=room_temp,
                    heating_tank_temp=heating_tank_temp,
                    do_level=reading["dissolved_oxygen"],
                    do_setpoint=targets.get("dissolved_oxygen_setpoint", 7.2),
                )
                update_adjusting_state_for_reading(reading, targets)
                socketio.emit("thermal_status_updated", get_thermal_indicator_state())

            socketio.sleep(interval)
