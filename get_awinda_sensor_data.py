#!/usr/bin/env python3
import argparse
import json
import sys
import time

import xsensdeviceapi as xda

from awinda_live import (
    DEFAULT_BAUDRATE,
    MtwCallback,
    WirelessMasterCallback,
    baudrate_label,
    load_devices,
    match_spec,
    output_config,
    parse_baudrate,
    pressure_fields,
    xs_array,
    xs_string,
)


RSSI_UNKNOWN_DBM = -128
RSSI_MAX_DBM = 0
UPDATE_RATE_HZ = 60
CONNECT_WINDOW_S = 20.0
READ_WINDOW_S = 1.0


def rssi_percent(rssi_dbm):
    if rssi_dbm is None or rssi_dbm <= RSSI_UNKNOWN_DBM:
        return None
    value = (rssi_dbm - RSSI_UNKNOWN_DBM) / (RSSI_MAX_DBM - RSSI_UNKNOWN_DBM)
    return round(max(0.0, min(100.0, value * 100.0)), 1)


def sensor_row(spec):
    return {
        "device_id": None,
        "suffix": spec.suffix,
        "tag": spec.tag,
        "name": spec.name,
        "enabled": spec.enabled,
        "connected": False,
        "packet_count": 0,
        "battery_percent": None,
        "rssi_dbm": None,
        "rssi_percent": None,
        "pressure_pa": None,
        "alert": None,
    }


def configure_status_output(device):
    attempts = [
        [
            (xda.XDI_PacketCounter, 0),
            (xda.XDI_Rssi, 0),
            (xda.XDI_BaroPressure, 50),
        ],
        [
            (xda.XDI_PacketCounter, 0),
            (xda.XDI_Rssi, 0),
        ],
    ]
    for items in attempts:
        if device.setOutputConfiguration(output_config(items)):
            return True
    return False


def scan_wireless_master():
    ports = xda.XsScanner_scanPorts()
    for port in xs_array(ports):
        if port.deviceId().isWirelessMaster():
            return port
    return None


def open_port(control, port, baudrate):
    detected_baudrate = int(port.baudrate())
    requested_baudrate = parse_baudrate(baudrate, detected_baudrate)
    if control.openPort(port.portName(), requested_baudrate):
        return requested_baudrate
    if requested_baudrate != detected_baudrate and control.openPort(port.portName(), detected_baudrate):
        return detected_baudrate
    return None


def current_enabled_mtws(control, id_prefix, specs):
    result = {}
    for device_id in xs_array(control.deviceIds()):
        if not device_id.isMtw():
            continue
        spec = match_spec(device_id, id_prefix, specs)
        if spec and spec.enabled:
            result[spec.suffix] = device_id
    return result


def apply_packet(row, packet):
    row["packet_count"] += 1
    if packet.containsRssi():
        row["rssi_dbm"] = int(packet.rssi())
        row["rssi_percent"] = rssi_percent(row["rssi_dbm"])
    if packet.containsPressure():
        row["pressure_pa"] = pressure_fields(packet.pressure()).get("pressure_pa")


def apply_battery(row, callback):
    battery = callback.battery_snapshot()
    if battery["battery_percent"] is not None:
        row["battery_percent"] = battery["battery_percent"]


def build_alerts(rows):
    alerts = []
    for row in rows:
        if not row["enabled"]:
            continue
        if not row["connected"]:
            row["alert"] = "missing_enabled_sensor"
            alerts.append("%s (%s) is enabled but not connected" % (row["suffix"], row["tag"]))
        elif row["packet_count"] == 0:
            row["alert"] = "no_data_from_enabled_sensor"
            alerts.append("%s (%s) connected but sent no data" % (row["suffix"], row["tag"]))
    return alerts


def read_awinda_sensor_data(
    devices_yaml,
    radio_channel,
    baudrate,
):
    id_prefix, specs = load_devices(devices_yaml)
    rows = {spec.suffix: sensor_row(spec) for spec in specs}
    enabled_specs = [spec for spec in specs if spec.enabled]

    control = xda.XsControl_construct()
    if not control:
        raise RuntimeError("Could not create XsControl")

    master = None
    callbacks = []
    station = None
    master_callback = WirelessMasterCallback()

    try:
        port = scan_wireless_master()
        if port is None:
            alerts = ["Awinda Station/Dongle not found"]
            return {
                "ok": False,
                "timestamp": time.time(),
                "station": None,
                "devices": list(rows.values()),
                "alerts": alerts,
            }

        opened_baudrate = open_port(control, port, baudrate)
        if opened_baudrate is None:
            raise RuntimeError("Could not open port %s" % port.portName())

        master = control.device(port.deviceId())
        if not master:
            raise RuntimeError("Could not create wireless master device")

        station = {
            "device_id": xs_string(master.deviceId()),
            "product_code": str(master.productCode()),
            "port": str(port.portName()),
            "baudrate": baudrate_label(opened_baudrate),
            "radio_channel": radio_channel,
            "update_rate_hz": UPDATE_RATE_HZ,
        }

        if not master.gotoConfig():
            raise RuntimeError("Could not put master in config mode")
        master.addCallbackHandler(master_callback)
        if master.isRadioEnabled():
            master.disableRadio()
        if not master.enableRadio(int(radio_channel)):
            raise RuntimeError("Could not enable radio channel %s" % radio_channel)

        start = time.monotonic()
        connected = {}
        while time.monotonic() - start < CONNECT_WINDOW_S:
            connected = current_enabled_mtws(control, id_prefix, enabled_specs)
            for device_id in connected.values():
                master.setDeviceAccepted(device_id)
            if len(connected) == len(enabled_specs):
                break
            time.sleep(0.2)

        supported_rates = [int(v) for v in xs_array(master.supportedUpdateRates())]
        if supported_rates and UPDATE_RATE_HZ not in supported_rates:
            raise RuntimeError("Awinda setup does not support fixed 60 Hz. Supported: %s" % supported_rates)
        if not master.setUpdateRate(UPDATE_RATE_HZ):
            raise RuntimeError("Could not set update rate to 60 Hz")

        for suffix, device_id in connected.items():
            device = control.device(device_id)
            spec = match_spec(device_id, id_prefix, specs)
            if not device or not spec:
                continue
            configure_status_output(device)
            callback = MtwCallback(device, spec)
            device.addCallbackHandler(callback)
            callbacks.append(callback)
            rows[suffix]["device_id"] = xs_string(device_id)
            rows[suffix]["connected"] = True

        if callbacks and not master.gotoMeasurement():
            raise RuntimeError("Could not put master in measurement mode")

        last_battery_request = 0.0
        start = time.monotonic()
        while time.monotonic() - start < READ_WINDOW_S:
            if callbacks and time.monotonic() - last_battery_request >= 1.0:
                for callback in callbacks:
                    callback.device.requestBatteryLevel()
                last_battery_request = time.monotonic()

            for callback in callbacks:
                row = rows[callback.spec.suffix]
                apply_battery(row, callback)
                for packet in callback.pop_all():
                    apply_packet(row, packet)
            time.sleep(0.01)

        for callback in callbacks:
            row = rows[callback.spec.suffix]
            apply_battery(row, callback)
            if row["rssi_dbm"] is None:
                try:
                    rssi_dbm = int(callback.device.lastKnownRssi())
                except Exception:
                    rssi_dbm = RSSI_UNKNOWN_DBM
                if rssi_dbm > RSSI_UNKNOWN_DBM:
                    row["rssi_dbm"] = rssi_dbm
                    row["rssi_percent"] = rssi_percent(rssi_dbm)

        devices = list(rows.values())
        alerts = build_alerts(devices)
        return {
            "ok": not alerts,
            "timestamp": time.time(),
            "station": station,
            "devices": devices,
            "alerts": alerts,
        }
    finally:
        for callback in callbacks:
            try:
                callback.device.removeCallbackHandler(callback)
            except Exception:
                pass
        if master:
            try:
                master.gotoConfig()
            except Exception:
                pass
            try:
                if master.isRadioEnabled():
                    master.disableRadio()
            except Exception:
                pass
            try:
                master.removeCallbackHandler(master_callback)
            except Exception:
                pass
        control.close()


def parse_args():
    parser = argparse.ArgumentParser(description="Return Awinda sensor status as JSON")
    parser.add_argument("--devices", default="devices.yaml")
    parser.add_argument("--radio-channel", type=int, default=25)
    parser.add_argument("--baudrate", default=DEFAULT_BAUDRATE)
    parser.add_argument("--pretty", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    try:
        payload = read_awinda_sensor_data(
            devices_yaml=args.devices,
            radio_channel=args.radio_channel,
            baudrate=args.baudrate,
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "timestamp": time.time(),
            "station": None,
            "devices": [],
            "alerts": [str(exc)],
        }
        print(json.dumps(payload, indent=2 if args.pretty else None), file=sys.stdout)
        return 1

    print(json.dumps(payload, indent=2 if args.pretty else None, sort_keys=args.pretty))
    return 0 if payload.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
