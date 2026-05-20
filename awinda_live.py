#!/usr/bin/env python3
import argparse
import json
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import yaml
import xsensdeviceapi as xda


DEFAULT_BAUDRATE = "auto"
DEFAULT_UPDATE_RATE_HZ = 60
DEFAULT_CONNECT_TIMEOUT_S = 30.0
DEFAULT_BATTERY_INTERVAL_S = 1.0

BAUDRATE_ALIASES = {
    "auto": None,
    "115200": xda.XBR_115k2,
    "115k2": xda.XBR_115k2,
    "230400": xda.XBR_230k4,
    "230k4": xda.XBR_230k4,
    "460800": xda.XBR_460k8,
    "460k8": xda.XBR_460k8,
    "921600": xda.XBR_921k6,
    "921k6": xda.XBR_921k6,
    "2000000": xda.XBR_2000k,
    "2000k": xda.XBR_2000k,
    "2m": xda.XBR_2000k,
}

BAUDRATE_NAMES = {
    xda.XBR_115k2: "115200",
    xda.XBR_230k4: "230400",
    xda.XBR_460k8: "460800",
    xda.XBR_921k6: "921600",
    xda.XBR_2000k: "2000000",
}


@dataclass(frozen=True)
class MtwSpec:
    suffix: str
    tag: str
    name: str
    enabled: bool = True


def log(message):
    print(message, file=sys.stderr, flush=True)


def xs_string(value):
    if hasattr(value, "toXsString"):
        value = value.toXsString()
    return str(value)


def xs_array(items):
    return [items[i] for i in range(items.size())]


def parse_baudrate(value, detected):
    text = str(value).strip().lower()
    if text in BAUDRATE_ALIASES:
        baudrate = BAUDRATE_ALIASES[text]
        return detected if baudrate is None else baudrate
    try:
        numeric = int(text)
    except ValueError as exc:
        raise ValueError("unknown baudrate %r" % value) from exc
    return BAUDRATE_ALIASES.get(str(numeric), numeric)


def baudrate_label(value):
    return BAUDRATE_NAMES.get(int(value), str(value))


def vector3(value):
    return [float(value[0]), float(value[1]), float(value[2])]


def vector4(value):
    return [float(value[0]), float(value[1]), float(value[2]), float(value[3])]


def pressure_fields(value):
    pressure = getattr(value, "m_pressure", value)
    age = getattr(value, "m_pressureAge", None)
    fields = {"pressure_pa": float(pressure)}
    if age is not None:
        fields["pressure_age"] = int(age)
    return fields


def load_devices(path):
    data = yaml.safe_load(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError("devices.yaml root must be a mapping")
    id_prefix = str(data.get("id_prefix", "")).upper()
    devices = data.get("devices")
    if not isinstance(devices, list):
        raise ValueError("devices.yaml must contain a devices list")

    specs = []
    for item in devices:
        suffix = str(item["suffix"]).upper()
        enabled = bool(item.get("enabled", True))
        specs.append(
            MtwSpec(
                suffix=suffix,
                tag=str(item["tag"]),
                name=str(item["name"]),
                enabled=enabled,
            )
        )
    return id_prefix, specs


def match_spec(device_id, id_prefix, specs):
    text = xs_string(device_id).upper()
    for spec in specs:
        if not spec.enabled:
            continue
        if id_prefix and not text.startswith(id_prefix):
            continue
        if text.endswith(spec.suffix):
            return spec
    return None


def output_config(items):
    config = xda.XsOutputConfigurationArray()
    for data_identifier, frequency in items:
        config.push_back(xda.XsOutputConfiguration(data_identifier, frequency))
    return config


def packet_to_dict(packet, callback):
    spec = callback.spec
    device_id = callback.device.deviceId()
    row = {
        "host_time": time.time(),
        "device_id": xs_string(device_id),
        "suffix": spec.suffix if spec else None,
        "tag": spec.tag if spec else None,
        "name": spec.name if spec else None,
    }
    battery = callback.battery_snapshot()
    if battery["battery_percent"] is not None:
        row.update(battery)

    if packet.containsPacketCounter():
        row["packet_counter"] = int(packet.packetCounter())
    if packet.containsStatus():
        row["status"] = int(packet.status())
    if packet.containsRssi():
        row["rssi"] = int(packet.rssi())
    if packet.containsOrientation():
        quat = packet.orientationQuaternion()
        euler = packet.orientationEuler()
        row["quaternion"] = vector4(quat)
        row["euler_deg"] = {
            "roll": float(euler.x()),
            "pitch": float(euler.y()),
            "yaw": float(euler.z()),
        }
    if packet.containsCalibratedAcceleration():
        row["acc_m_s2"] = vector3(packet.calibratedAcceleration())
    if packet.containsCalibratedGyroscopeData():
        row["gyr_rad_s"] = vector3(packet.calibratedGyroscopeData())
    if packet.containsCalibratedMagneticField():
        row["mag"] = vector3(packet.calibratedMagneticField())
    if packet.containsFreeAcceleration():
        row["free_acc_m_s2"] = vector3(packet.freeAcceleration())
    if packet.containsPressure():
        row.update(pressure_fields(packet.pressure()))
    if packet.containsVelocityIncrement():
        row["delta_v_m_s"] = vector3(packet.velocityIncrement())
    if packet.containsOrientationIncrement():
        row["delta_q"] = vector4(packet.orientationIncrement())

    return row


class WirelessMasterCallback(xda.XsCallback):
    def __init__(self):
        xda.XsCallback.__init__(self)
        self._lock = Lock()
        self._connected = {}

    def onConnectivityChanged(self, dev, new_state):
        device_id = xs_string(dev.deviceId())
        with self._lock:
            if int(new_state) == int(xda.XCS_Wireless):
                self._connected[device_id] = dev
                log("MTw connected: %s" % device_id)
            else:
                self._connected.pop(device_id, None)
                log("MTw disconnected/state %s: %s" % (int(new_state), device_id))

    def connected_ids(self):
        with self._lock:
            return set(self._connected.keys())


class MtwCallback(xda.XsCallback):
    def __init__(self, device, spec, max_packets=300):
        xda.XsCallback.__init__(self)
        self.device = device
        self.spec = spec
        self._packets = deque(maxlen=max_packets)
        self._battery_percent = None
        self._battery_time = None
        self._lock = Lock()

    def onLiveDataAvailable(self, dev, packet):
        with self._lock:
            self._packets.append(xda.XsDataPacket(packet))

    def onInfoResponse(self, dev, request):
        if int(request) != int(xda.XIR_BatteryLevel):
            return
        with self._lock:
            self._battery_percent = int(dev.batteryLevel())
            self._battery_time = time.time()

    def pop_all(self):
        with self._lock:
            packets = list(self._packets)
            self._packets.clear()
        return packets

    def battery_snapshot(self):
        with self._lock:
            if self._battery_percent is None:
                return {"battery_percent": None, "battery_age_s": None}
            return {
                "battery_percent": self._battery_percent,
                "battery_age_s": round(time.time() - self._battery_time, 3),
            }


class AwindaLive:
    def __init__(self, devices_yaml, radio_channel, baudrate, update_rate, wait_seconds):
        self.devices_yaml = devices_yaml
        self.radio_channel = radio_channel
        self.baudrate = baudrate
        self.update_rate = update_rate
        self.wait_seconds = wait_seconds
        self.id_prefix, self.specs = load_devices(devices_yaml)
        self.enabled_specs = [s for s in self.specs if s.enabled]
        self.control = None
        self.master = None
        self.master_port = None
        self.active_update_rate = update_rate
        self.master_callback = WirelessMasterCallback()
        self.mtw_callbacks = []
        self._next_battery_index = 0
        self._last_battery_request = 0.0

    def run(self, duration, print_every):
        self.open()
        try:
            self.stream(duration, print_every)
        finally:
            self.close()

    def open(self):
        log("Creating XsControl")
        self.control = xda.XsControl_construct()
        if not self.control:
            raise RuntimeError("Could not create XsControl")

        self.master_port = self.find_wireless_master()
        did = self.master_port.deviceId()
        log("Wireless master found: %s on %s" % (xs_string(did), self.master_port.portName()))

        detected_baudrate = int(self.master_port.baudrate())
        requested_baudrate = parse_baudrate(self.baudrate, detected_baudrate)
        if not self.open_master_port(requested_baudrate, detected_baudrate):
            raise RuntimeError("Could not open port %s" % self.master_port.portName())

        self.master = self.control.device(did)
        if not self.master:
            raise RuntimeError("Could not create wireless master device")

        log("Master product: %s" % self.master.productCode())

        if not self.master.gotoConfig():
            raise RuntimeError("Could not put master in config mode")

        self.master.addCallbackHandler(self.master_callback)

        if self.master.isRadioEnabled():
            log("Disabling previous radio session")
            if not self.master.disableRadio():
                raise RuntimeError("Could not disable previous radio session")

        log("Enabling radio channel %s" % self.radio_channel)
        if not self.master.enableRadio(self.radio_channel):
            raise RuntimeError("Could not enable radio channel %s" % self.radio_channel)

        self.wait_for_enabled_mtws()
        self.set_update_rate()
        self.attach_mtw_callbacks()

        log("Starting measurement")
        if not self.master.gotoMeasurement():
            raise RuntimeError("Could not put master in measurement mode")

    def find_wireless_master(self):
        log("Scanning ports")
        ports = xda.XsScanner_scanPorts()
        for port in xs_array(ports):
            if port.deviceId().isWirelessMaster():
                return port
        raise RuntimeError("No Awinda Station/Dongle found")

    def open_master_port(self, requested_baudrate, detected_baudrate):
        port_name = self.master_port.portName()
        log(
            "Opening port %s at %s baud (Xsens code %s)"
            % (port_name, baudrate_label(requested_baudrate), requested_baudrate)
        )
        if self.control.openPort(port_name, requested_baudrate):
            return True
        if requested_baudrate == detected_baudrate:
            return False
        log(
            "Retrying with scanner-detected baudrate %s (Xsens code %s)"
            % (baudrate_label(detected_baudrate), detected_baudrate)
        )
        return self.control.openPort(port_name, detected_baudrate)

    def current_mtw_ids(self):
        result = []
        for did in xs_array(self.control.deviceIds()):
            if did.isMtw():
                result.append(did)
        return result

    def wait_for_enabled_mtws(self):
        enabled_suffixes = {spec.suffix for spec in self.enabled_specs}
        if enabled_suffixes:
            log("Enabled MTw suffixes: %s" % ", ".join(sorted(enabled_suffixes)))
        else:
            log("No enabled MTw configured")

        start = time.monotonic()
        last_report = 0
        while True:
            mtw_ids = self.current_mtw_ids()
            connected = {}
            for did in mtw_ids:
                spec = match_spec(did, self.id_prefix, self.specs)
                if spec:
                    connected[spec.suffix] = did
                    self.master.setDeviceAccepted(did)

            missing = sorted(enabled_suffixes - set(connected))
            now = time.monotonic()
            if now - last_report >= 1:
                labels = []
                for suffix, did in sorted(connected.items()):
                    spec = match_spec(did, self.id_prefix, self.specs)
                    labels.append("%s=%s" % (suffix, spec.tag if spec else xs_string(did)))
                log("Connected configured MTw: %s" % (", ".join(labels) if labels else "none"))
                if missing:
                    log("Missing enabled MTw: %s" % ", ".join(missing))
                last_report = now

            if not missing:
                return
            if now - start > self.wait_seconds:
                raise RuntimeError("Missing enabled MTw after timeout: %s" % ", ".join(missing))
            time.sleep(0.2)

    def set_update_rate(self):
        supported = [int(v) for v in xs_array(self.master.supportedUpdateRates())]
        if supported and self.update_rate not in supported:
            raise RuntimeError("Awinda setup does not support fixed %s Hz. Supported: %s" % (self.update_rate, supported))
        if supported:
            log("Supported update rates: %s" % ", ".join(map(str, supported)))
        log("Setting update rate to %s Hz" % self.update_rate)
        if not self.master.setUpdateRate(self.update_rate):
            raise RuntimeError("Could not set update rate to %s Hz" % self.update_rate)
        self.active_update_rate = self.update_rate

    def attach_mtw_callbacks(self):
        mtw_ids = self.current_mtw_ids()
        configured = []
        for did in mtw_ids:
            spec = match_spec(did, self.id_prefix, self.specs)
            if not spec:
                continue
            device = self.control.device(did)
            if not device:
                continue
            self.configure_mtw_output(device, spec)
            callback = MtwCallback(device, spec)
            device.addCallbackHandler(callback)
            self.mtw_callbacks.append(callback)
            configured.append("%s=%s" % (spec.suffix, spec.tag))

        if not self.mtw_callbacks:
            raise RuntimeError("No configured MTw connected")
        log("Callbacks attached: %s" % ", ".join(configured))

    def configure_mtw_output(self, device, spec):
        hz = int(self.active_update_rate)
        attempts = [
            (
                "full",
                [
                    (xda.XDI_PacketCounter, 0),
                    (xda.XDI_StatusWord, 0),
                    (xda.XDI_Rssi, 0),
                    (xda.XDI_Quaternion, hz),
                    (xda.XDI_Acceleration, hz),
                    (xda.XDI_RateOfTurn, hz),
                    (xda.XDI_MagneticField, hz),
                    (xda.XDI_BaroPressure, min(hz, 50)),
                ],
            ),
            (
                "no_pressure",
                [
                    (xda.XDI_PacketCounter, 0),
                    (xda.XDI_StatusWord, 0),
                    (xda.XDI_Rssi, 0),
                    (xda.XDI_Quaternion, hz),
                    (xda.XDI_Acceleration, hz),
                    (xda.XDI_RateOfTurn, hz),
                    (xda.XDI_MagneticField, hz),
                ],
            ),
            (
                "minimum",
                [
                    (xda.XDI_PacketCounter, 0),
                    (xda.XDI_StatusWord, 0),
                    (xda.XDI_Quaternion, hz),
                ],
            ),
        ]
        for label, items in attempts:
            config = output_config(items)
            if device.setOutputConfiguration(config):
                log("Output config %s applied to %s (%s)" % (label, spec.suffix, spec.tag))
                return
        log("Could not change output config for %s (%s); keeping device default" % (spec.suffix, spec.tag))

    def request_next_battery(self):
        if not self.mtw_callbacks:
            return
        now = time.monotonic()
        if now - self._last_battery_request < DEFAULT_BATTERY_INTERVAL_S:
            return
        callback = self.mtw_callbacks[self._next_battery_index % len(self.mtw_callbacks)]
        callback.device.requestBatteryLevel()
        self._last_battery_request = now
        self._next_battery_index += 1

    def stream(self, duration, print_every):
        start = time.monotonic()
        counters = {}
        log("Streaming data; press Ctrl+C to stop")
        while duration <= 0 or time.monotonic() - start < duration:
            self.request_next_battery()
            for callback in self.mtw_callbacks:
                did = callback.device.deviceId()
                key = xs_string(did)
                count = counters.get(key, 0)
                for packet in callback.pop_all():
                    count += 1
                    if count % print_every == 0:
                        print(json.dumps(packet_to_dict(packet, callback)), flush=True)
                counters[key] = count
            time.sleep(0.005)

    def close(self):
        log("Closing")
        for callback in self.mtw_callbacks:
            try:
                callback.device.removeCallbackHandler(callback)
            except Exception:
                pass
        self.mtw_callbacks = []

        if self.master:
            try:
                self.master.gotoConfig()
            except Exception:
                pass
            try:
                if self.master.isRadioEnabled():
                    self.master.disableRadio()
            except Exception:
                pass
            try:
                self.master.removeCallbackHandler(self.master_callback)
            except Exception:
                pass

        if self.control:
            try:
                self.control.close()
            except Exception:
                pass


def parse_args():
    parser = argparse.ArgumentParser(description="Read MTw data through an Xsens Awinda Station/Dongle")
    parser.add_argument("--devices", default="devices.yaml")
    parser.add_argument("--radio-channel", type=int, default=25)
    parser.add_argument("--baudrate", default=DEFAULT_BAUDRATE)
    parser.add_argument("--duration", type=float, default=0, help="Seconds to stream. 0 means until Ctrl+C.")
    parser.add_argument("--print-every", type=int, default=1, help="Print one JSON row every N packets per MTw.")
    return parser.parse_args()


def main():
    args = parse_args()
    try:
        app = AwindaLive(
            devices_yaml=args.devices,
            radio_channel=args.radio_channel,
            baudrate=args.baudrate,
            update_rate=DEFAULT_UPDATE_RATE_HZ,
            wait_seconds=DEFAULT_CONNECT_TIMEOUT_S,
        )
        app.run(duration=args.duration, print_every=max(1, args.print_every))
    except KeyboardInterrupt:
        log("Interrupted")
    except Exception as exc:
        log("ERROR: %s" % exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
