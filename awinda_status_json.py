#!/usr/bin/env python3
import argparse
import json
import time

from awinda_live import (
    DEFAULT_BAUDRATE,
    DEFAULT_UPDATE_RATE_HZ,
    AwindaLive,
    pressure_fields,
    xs_string,
)


RSSI_UNKNOWN_DBM = -128
RSSI_MAX_DBM = 0


def rssi_percent(rssi_dbm):
    if rssi_dbm is None or rssi_dbm <= RSSI_UNKNOWN_DBM:
        return None
    value = (rssi_dbm - RSSI_UNKNOWN_DBM) / (RSSI_MAX_DBM - RSSI_UNKNOWN_DBM)
    return round(max(0.0, min(100.0, value * 100.0)), 1)


def empty_sensor(callback):
    spec = callback.spec
    return {
        "device_id": xs_string(callback.device.deviceId()),
        "suffix": spec.suffix,
        "tag": spec.tag,
        "name": spec.name,
        "battery_percent": None,
        "rssi_dbm": None,
        "rssi_percent": None,
        "pressure_pa": None,
    }


def update_sensor_from_packet(sensor, packet):
    if packet.containsRssi():
        sensor["rssi_dbm"] = int(packet.rssi())
        sensor["rssi_percent"] = rssi_percent(sensor["rssi_dbm"])

    if packet.containsPressure():
        pressure = pressure_fields(packet.pressure())
        sensor["pressure_pa"] = pressure.get("pressure_pa")


def update_sensor_from_battery(sensor, callback):
    battery = callback.battery_snapshot()
    if battery["battery_percent"] is not None:
        sensor["battery_percent"] = battery["battery_percent"]


def update_sensor_from_device_fallback(sensor, callback):
    if sensor["rssi_dbm"] is None:
        try:
            rssi_dbm = int(callback.device.lastKnownRssi())
        except Exception:
            rssi_dbm = RSSI_UNKNOWN_DBM
        if rssi_dbm > RSSI_UNKNOWN_DBM:
            sensor["rssi_dbm"] = rssi_dbm
            sensor["rssi_percent"] = rssi_percent(rssi_dbm)

    if sensor["battery_percent"] is None:
        try:
            battery_percent = int(callback.device.batteryLevel())
        except Exception:
            battery_percent = 0
        if battery_percent > 0:
            sensor["battery_percent"] = battery_percent


def read_status_json(
    devices_yaml="devices.yaml",
    radio_channel=25,
    baudrate=DEFAULT_BAUDRATE,
    update_rate=DEFAULT_UPDATE_RATE_HZ,
    wait_seconds=30,
    sample_seconds=4,
):
    awinda = AwindaLive(
        devices_yaml=devices_yaml,
        radio_channel=radio_channel,
        baudrate=baudrate,
        update_rate=update_rate,
        wait_seconds=wait_seconds,
    )

    awinda.open()
    try:
        sensors = {xs_string(cb.device.deviceId()): empty_sensor(cb) for cb in awinda.mtw_callbacks}
        start = time.monotonic()

        while time.monotonic() - start < sample_seconds:
            awinda.request_next_battery()
            for callback in awinda.mtw_callbacks:
                key = xs_string(callback.device.deviceId())
                sensor = sensors[key]
                update_sensor_from_battery(sensor, callback)
                for packet in callback.pop_all():
                    update_sensor_from_packet(sensor, packet)
            time.sleep(0.01)

        for callback in awinda.mtw_callbacks:
            key = xs_string(callback.device.deviceId())
            update_sensor_from_battery(sensors[key], callback)
            update_sensor_from_device_fallback(sensors[key], callback)

        return {
            "timestamp": time.time(),
            "station": {
                "device_id": xs_string(awinda.master.deviceId()),
                "product_code": str(awinda.master.productCode()),
                "radio_channel": radio_channel,
                "update_rate_hz": awinda.active_update_rate,
            },
            "devices": list(sensors.values()),
        }
    finally:
        awinda.close()


def parse_args():
    parser = argparse.ArgumentParser(description="Return MTw internal status as JSON")
    parser.add_argument("--devices", default="devices.yaml")
    parser.add_argument("--radio-channel", type=int, default=25)
    parser.add_argument("--baudrate", default=DEFAULT_BAUDRATE)
    parser.add_argument("--update-rate", type=int, default=DEFAULT_UPDATE_RATE_HZ)
    parser.add_argument("--wait-seconds", type=float, default=30)
    parser.add_argument("--sample-seconds", type=float, default=4)
    parser.add_argument("--pretty", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    payload = read_status_json(
        devices_yaml=args.devices,
        radio_channel=args.radio_channel,
        baudrate=args.baudrate,
        update_rate=args.update_rate,
        wait_seconds=args.wait_seconds,
        sample_seconds=args.sample_seconds,
    )
    if args.pretty:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
