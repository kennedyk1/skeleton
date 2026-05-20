#!/usr/bin/env python3
import csv
import time
from datetime import datetime
from pathlib import Path
from threading import Event, RLock, Thread

import xsensdeviceapi as xda

from awinda_live import (
    MtwCallback,
    WirelessMasterCallback,
    baudrate_label,
    load_devices,
    match_spec,
    output_config,
    parse_baudrate,
    pressure_fields,
    vector3,
    vector4,
    xs_array,
    xs_string,
)


UPDATE_RATE_HZ = 60
CONNECT_TIMEOUT_S = 20.0
PARTIAL_CONNECT_TIMEOUT_S = 8.0
SERIAL_RECONNECT_DELAY_S = 5.0
BATTERY_INTERVAL_S = 10.0
STALE_SENSOR_AFTER_S = 3.0
CSV_ROW_WAIT_S = 0.08
ATTACH_RETRY_INTERVAL_S = 3.0
ORIENTATION_RESET_SETTLE_S = 0.5
RSSI_UNKNOWN_DBM = -128
RSSI_MAX_DBM = 0
BAUDRATE_OPTIONS = ["auto", "2000000", "115200", "230400", "460800", "921600"]


def rssi_percent(rssi_dbm):
    if rssi_dbm is None or rssi_dbm <= RSSI_UNKNOWN_DBM:
        return None
    value = (rssi_dbm - RSSI_UNKNOWN_DBM) / (RSSI_MAX_DBM - RSSI_UNKNOWN_DBM)
    return round(max(0.0, min(100.0, value * 100.0)), 1)


def iso_timestamp():
    return datetime.now().isoformat(timespec="milliseconds")


def csv_value(value):
    if value is None:
        return ""
    if isinstance(value, float):
        return "%.9g" % value
    return value


class AwindaController:
    def __init__(self, devices_yaml, radio_channel, baudrate):
        self.devices_yaml = str(devices_yaml)
        self.radio_channel = int(radio_channel)
        self.baudrate = str(baudrate)
        self.id_prefix = ""
        self.specs = []
        self.enabled_specs = []

        self.control = None
        self.master = None
        self.master_port = None
        self.station = None
        self.master_callback = WirelessMasterCallback()
        self.mtw_callbacks = {}

        self._lock = RLock()
        self._stop_event = Event()
        self._thread = None
        self._latest = {}
        self._packet_counts = {}
        self._packet_times = {}
        self._last_battery_request = 0.0
        self._last_attach_retry = 0.0
        self._alerts = []

        self._recording = False
        self._record_file = None
        self._record_writer = None
        self._record_path = None
        self._record_started_at = None
        self._pending_rows = {}

    @property
    def is_serial_connected(self):
        return self.control is not None and self.master is not None

    @property
    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_recording(self):
        with self._lock:
            return self._recording

    @property
    def recording_path(self):
        with self._lock:
            return self._record_path

    @property
    def recording_started_at(self):
        with self._lock:
            return self._record_started_at

    def connect_serial_port(self):
        if self.is_serial_connected:
            self.disconnect_serial_port()
            time.sleep(SERIAL_RECONNECT_DELAY_S)
        elif self.control is not None or self.master is not None or self.master_port is not None:
            self._close_station()
            time.sleep(SERIAL_RECONNECT_DELAY_S)
        try:
            self.id_prefix, self.specs = load_devices(self.devices_yaml)
            self.enabled_specs = [spec for spec in self.specs if spec.enabled]
            self._open_station()
        except Exception:
            self._close_station()
            raise

    def disconnect_serial_port(self):
        self.stop()

    def start(self, require_all=False):
        if self.is_running:
            if require_all:
                self._raise_if_missing_enabled()
            return

        try:
            if not self.is_serial_connected:
                self.connect_serial_port()
            elif not self.specs:
                self.id_prefix, self.specs = load_devices(self.devices_yaml)
                self.enabled_specs = [spec for spec in self.specs if spec.enabled]
            if not self.enabled_specs:
                raise RuntimeError("No enabled MTw configured in devices.yaml")

            self._configure_wireless()
            connected = self._wait_for_enabled(require_all=require_all)
            if require_all:
                self._raise_if_missing_enabled(connected)
            self._set_update_rate()
            self._attach_enabled(connected)
            self._goto_measurement()

            self._stop_event.clear()
            self._thread = Thread(target=self._run, name="AwindaController", daemon=True)
            self._thread.start()
        except Exception:
            self._close_station()
            raise

    def stop(self):
        self.stop_recording()
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._thread = None
        self._close_station()

    def start_recording(self, log_dir, log_name, imu_reset_on_record=True):
        if not self.is_running:
            self.start(require_all=True)
        self._raise_if_missing_enabled()
        if imu_reset_on_record:
            self.reset_enabled_orientations()

        Path(log_dir).mkdir(parents=True, exist_ok=True)
        name = (log_name or "").strip() or datetime.now().strftime("%Y-%m-%d-%H-%M-%S")
        path = Path(log_dir) / ("%s.csv" % name)
        fieldnames = self._csv_fieldnames()
        record_file = path.open("w", newline="")
        writer = csv.DictWriter(record_file, fieldnames=fieldnames)
        writer.writeheader()
        record_file.flush()

        with self._lock:
            self._pending_rows = {}
            self._record_file = record_file
            self._record_writer = writer
            self._record_path = str(path)
            self._record_started_at = iso_timestamp()
            self._recording = True

    def stop_recording(self):
        with self._lock:
            if not self._recording and self._record_file is None:
                return
            self._flush_pending_rows_locked(force=True)
            self._recording = False
            record_file = self._record_file
            self._record_file = None
            self._record_writer = None
            self._pending_rows = {}
        if record_file:
            record_file.close()

    def reset_enabled_orientations(self):
        failures = []
        reset_suffixes = []
        for spec in self.enabled_specs:
            callback = self.mtw_callbacks.get(spec.suffix)
            if callback is None:
                failures.append(spec.suffix)
                continue
            if not callback.device.resetOrientation(xda.XRM_Heading):
                failures.append(spec.suffix)
                continue
            reset_suffixes.append(spec.suffix)
        if failures:
            raise RuntimeError("Could not reset IMU orientation for: %s" % ", ".join(failures))
        time.sleep(ORIENTATION_RESET_SETTLE_S)
        for callback in self.mtw_callbacks.values():
            callback.pop_all()
        with self._lock:
            for suffix in reset_suffixes:
                self._latest.pop(suffix, None)
                self._packet_counts[suffix] = 0
                self._packet_times.pop(suffix, None)
            self._pending_rows = {}
        return reset_suffixes

    def snapshot(self):
        with self._lock:
            station = dict(self.station) if self.station else None
            latest = {key: dict(value) for key, value in self._latest.items()}
            packet_counts = dict(self._packet_counts)
            packet_times = dict(self._packet_times)
            callbacks = dict(self.mtw_callbacks)
            alerts = list(self._alerts)

        now = time.monotonic()
        devices = []
        for spec in self.specs:
            sample = latest.get(spec.suffix, {})
            callback = callbacks.get(spec.suffix)
            connected = callback is not None
            row = {
                "device_id": sample.get("device_id"),
                "suffix": spec.suffix,
                "tag": spec.tag,
                "name": spec.name,
                "enabled": spec.enabled,
                "connected": connected,
                "packet_count": packet_counts.get(spec.suffix, 0),
                "battery_percent": None,
                "rssi_dbm": sample.get("rssi_dbm"),
                "rssi_percent": sample.get("rssi_percent"),
                "pressure_pa": sample.get("pressure_pa"),
                "packet_counter": sample.get("packet_counter"),
                "status": sample.get("status"),
                "quat_w": sample.get("quat_w"),
                "quat_x": sample.get("quat_x"),
                "quat_y": sample.get("quat_y"),
                "quat_z": sample.get("quat_z"),
                "acc_x_m_s2": sample.get("acc_x_m_s2"),
                "acc_y_m_s2": sample.get("acc_y_m_s2"),
                "acc_z_m_s2": sample.get("acc_z_m_s2"),
                "gyr_x_rad_s": sample.get("gyr_x_rad_s"),
                "gyr_y_rad_s": sample.get("gyr_y_rad_s"),
                "gyr_z_rad_s": sample.get("gyr_z_rad_s"),
                "mag_x": sample.get("mag_x"),
                "mag_y": sample.get("mag_y"),
                "mag_z": sample.get("mag_z"),
                "alert": None,
            }
            if callback:
                battery = callback.battery_snapshot()
                row["battery_percent"] = battery["battery_percent"]
            if spec.enabled and not connected:
                row["alert"] = "missing_enabled_sensor"
            elif spec.enabled and now - packet_times.get(spec.suffix, 0) > STALE_SENSOR_AFTER_S:
                row["alert"] = "no_data_from_enabled_sensor"
            devices.append(row)

        for row in devices:
            if row["alert"]:
                alerts.append("%s (%s): %s" % (row["suffix"], row["tag"], row["alert"]))

        return {
            "ok": not alerts,
            "timestamp": time.time(),
            "station": station,
            "devices": devices,
            "alerts": alerts,
            "recording": self.is_recording,
            "recording_path": self.recording_path,
            "recording_started_at": self.recording_started_at,
        }

    def _open_station(self):
        self.control = xda.XsControl_construct()
        if not self.control:
            raise RuntimeError("Could not create XsControl")

        ports = xda.XsScanner_scanPorts()
        for port in xs_array(ports):
            if port.deviceId().isWirelessMaster():
                self.master_port = port
                break
        if self.master_port is None:
            raise RuntimeError("No Awinda Station/Dongle found")

        detected_baudrate = int(self.master_port.baudrate())
        requested_baudrate = parse_baudrate(self.baudrate, detected_baudrate)
        if not self.control.openPort(self.master_port.portName(), requested_baudrate):
            if requested_baudrate == detected_baudrate or not self.control.openPort(
                self.master_port.portName(), detected_baudrate
            ):
                raise RuntimeError("Could not open port %s" % self.master_port.portName())
            requested_baudrate = detected_baudrate

        self.master = self.control.device(self.master_port.deviceId())
        if not self.master:
            raise RuntimeError("Could not create wireless master device")

        self.station = {
            "device_id": xs_string(self.master.deviceId()),
            "product_code": str(self.master.productCode()),
            "port": str(self.master_port.portName()),
            "baudrate": baudrate_label(requested_baudrate),
            "radio_channel": self.radio_channel,
            "update_rate_hz": UPDATE_RATE_HZ,
        }

    def _configure_wireless(self):
        if not self.master.gotoConfig():
            raise RuntimeError("Could not put master in config mode")
        self.master.addCallbackHandler(self.master_callback)
        if self.master.isRadioEnabled() and not self.master.disableRadio():
            raise RuntimeError("Could not disable previous radio session")
        if not self.master.enableRadio(self.radio_channel):
            raise RuntimeError("Could not enable radio channel %s" % self.radio_channel)

    def _set_update_rate(self):
        supported = [int(value) for value in xs_array(self.master.supportedUpdateRates())]
        if supported and UPDATE_RATE_HZ not in supported:
            raise RuntimeError("Awinda setup does not support fixed 60 Hz. Supported: %s" % supported)
        if not self.master.setUpdateRate(UPDATE_RATE_HZ):
            raise RuntimeError("Could not set update rate to 60 Hz")

    def _wait_for_enabled(self, require_all=False):
        connected = {}
        start = time.monotonic()
        timeout_s = CONNECT_TIMEOUT_S if require_all else PARTIAL_CONNECT_TIMEOUT_S
        while time.monotonic() - start < timeout_s:
            connected.update(self._connected_enabled_ids())
            if len(connected) == len(self.enabled_specs):
                break
            time.sleep(0.2)
        self._alerts = []
        return connected

    def _connected_enabled_ids(self):
        connected = {}
        for device_id in xs_array(self.control.deviceIds()):
            if not device_id.isMtw():
                continue
            spec = match_spec(device_id, self.id_prefix, self.enabled_specs)
            if not spec:
                continue
            self.master.setDeviceAccepted(device_id)
            connected[spec.suffix] = device_id
        return connected

    def _attach_enabled(self, connected):
        for suffix, device_id in connected.items():
            if suffix in self.mtw_callbacks:
                continue
            spec = match_spec(device_id, self.id_prefix, self.enabled_specs)
            if not spec:
                continue
            device = self.control.device(device_id)
            if not device:
                continue
            self._configure_mtw_output(device)
            callback = MtwCallback(device, spec, max_packets=2000)
            device.addCallbackHandler(callback)
            self.mtw_callbacks[spec.suffix] = callback
            with self._lock:
                self._packet_counts.setdefault(spec.suffix, 0)
                self._packet_times[spec.suffix] = time.monotonic()

    def _raise_if_missing_enabled(self, connected=None):
        available = set(self.mtw_callbacks)
        if connected is not None:
            available.update(connected)
        missing = [spec.suffix for spec in self.enabled_specs if spec.suffix not in available]
        if missing:
            raise RuntimeError("Missing enabled MTw: %s" % ", ".join(missing))

    def _configure_mtw_output(self, device):
        config = output_config(
            [
                (xda.XDI_PacketCounter, 0),
                (xda.XDI_StatusWord, 0),
                (xda.XDI_Rssi, 0),
                (xda.XDI_Quaternion, UPDATE_RATE_HZ),
                (xda.XDI_Acceleration, UPDATE_RATE_HZ),
                (xda.XDI_RateOfTurn, UPDATE_RATE_HZ),
                (xda.XDI_MagneticField, UPDATE_RATE_HZ),
                (xda.XDI_BaroPressure, 50),
            ]
        )
        if not device.setOutputConfiguration(config):
            raise RuntimeError("Could not configure MTw output")

    def _goto_measurement(self):
        if self.mtw_callbacks and not self.master.gotoMeasurement():
            raise RuntimeError("Could not put master in measurement mode")

    def _run(self):
        while not self._stop_event.is_set():
            self._attach_late_enabled_if_needed()
            self._request_battery_if_needed()
            for suffix, callback in list(self.mtw_callbacks.items()):
                for packet in callback.pop_all():
                    sample = self._packet_to_sample(callback, packet)
                    self._handle_sample(suffix, sample)
            with self._lock:
                self._flush_pending_rows_locked(force=False)
            time.sleep(0.005)

    def _attach_late_enabled_if_needed(self):
        if self.is_recording:
            return
        missing = [spec for spec in self.enabled_specs if spec.suffix not in self.mtw_callbacks]
        if not missing:
            return
        now = time.monotonic()
        if now - self._last_attach_retry < ATTACH_RETRY_INTERVAL_S:
            return
        self._last_attach_retry = now
        try:
            self.master.gotoConfig()
            connected = self._connected_enabled_ids()
            self._set_update_rate()
            self._attach_enabled(connected)
            self._goto_measurement()
        except Exception as exc:
            with self._lock:
                self._alerts = [str(exc)]

    def _request_battery_if_needed(self):
        now = time.monotonic()
        if now - self._last_battery_request < BATTERY_INTERVAL_S:
            return
        for callback in list(self.mtw_callbacks.values()):
            try:
                callback.device.requestBatteryLevel()
            except Exception:
                pass
        self._last_battery_request = now

    def _packet_to_sample(self, callback, packet):
        spec = callback.spec
        sample = {
            "device_id": xs_string(callback.device.deviceId()),
            "suffix": spec.suffix,
            "tag": spec.tag,
            "name": spec.name,
            "host_time": time.time(),
        }
        if packet.containsPacketCounter():
            sample["packet_counter"] = int(packet.packetCounter())
        if packet.containsStatus():
            sample["status"] = int(packet.status())
        if packet.containsRssi():
            sample["rssi_dbm"] = int(packet.rssi())
            sample["rssi_percent"] = rssi_percent(sample["rssi_dbm"])
        if packet.containsOrientation():
            quat = vector4(packet.orientationQuaternion())
            sample["quat_w"], sample["quat_x"], sample["quat_y"], sample["quat_z"] = quat
        if packet.containsCalibratedAcceleration():
            acc = vector3(packet.calibratedAcceleration())
            sample["acc_x_m_s2"], sample["acc_y_m_s2"], sample["acc_z_m_s2"] = acc
        if packet.containsCalibratedGyroscopeData():
            gyr = vector3(packet.calibratedGyroscopeData())
            sample["gyr_x_rad_s"], sample["gyr_y_rad_s"], sample["gyr_z_rad_s"] = gyr
        if packet.containsCalibratedMagneticField():
            mag = vector3(packet.calibratedMagneticField())
            sample["mag_x"], sample["mag_y"], sample["mag_z"] = mag
        if packet.containsPressure():
            sample["pressure_pa"] = pressure_fields(packet.pressure()).get("pressure_pa")
        battery = callback.battery_snapshot()
        if battery["battery_percent"] is not None:
            sample["battery_percent"] = battery["battery_percent"]
        return sample

    def _handle_sample(self, suffix, sample):
        with self._lock:
            packet_counter = sample.get("packet_counter")
            merged = dict(self._latest.get(suffix, {}))
            for key, value in sample.items():
                if value is not None:
                    merged[key] = value
            self._latest[suffix] = merged
            self._packet_counts[suffix] = self._packet_counts.get(suffix, 0) + 1
            self._packet_times[suffix] = time.monotonic()
            if self._recording and packet_counter is not None:
                self._queue_record_sample_locked(suffix, merged, packet_counter)

    def _csv_fieldnames(self):
        fieldnames = ["timestamp", "packet_counter"]
        for spec in self.enabled_specs:
            prefix = spec.suffix
            fieldnames.extend(
                [
                    "%s_device_id" % prefix,
                    "%s_tag" % prefix,
                    "%s_name" % prefix,
                    "%s_status" % prefix,
                    "%s_quat_w" % prefix,
                    "%s_quat_x" % prefix,
                    "%s_quat_y" % prefix,
                    "%s_quat_z" % prefix,
                    "%s_acc_x_m_s2" % prefix,
                    "%s_acc_y_m_s2" % prefix,
                    "%s_acc_z_m_s2" % prefix,
                    "%s_gyr_x_rad_s" % prefix,
                    "%s_gyr_y_rad_s" % prefix,
                    "%s_gyr_z_rad_s" % prefix,
                    "%s_mag_x" % prefix,
                    "%s_mag_y" % prefix,
                    "%s_mag_z" % prefix,
                    "%s_pressure_pa" % prefix,
                ]
            )
        return fieldnames

    def _queue_record_sample_locked(self, suffix, sample, packet_counter):
        if self._record_writer is None:
            return
        entry = self._pending_rows.setdefault(
            packet_counter,
            {"created": time.monotonic(), "timestamp": iso_timestamp(), "samples": {}},
        )
        entry["samples"][suffix] = sample
        if len(entry["samples"]) >= len(self.enabled_specs):
            self._write_pending_row_locked(packet_counter)

    def _flush_pending_rows_locked(self, force=False):
        now = time.monotonic()
        for packet_counter, entry in list(self._pending_rows.items()):
            if force or now - entry["created"] >= CSV_ROW_WAIT_S:
                self._write_pending_row_locked(packet_counter)

    def _write_pending_row_locked(self, packet_counter):
        if self._record_writer is None:
            return
        entry = self._pending_rows.pop(packet_counter, None)
        if not entry:
            return
        row = {"timestamp": entry["timestamp"], "packet_counter": packet_counter}
        for spec in self.enabled_specs:
            sample = entry["samples"].get(spec.suffix, {})
            prefix = spec.suffix
            row.update(
                {
                    "%s_device_id" % prefix: csv_value(sample.get("device_id")),
                    "%s_tag" % prefix: csv_value(spec.tag if sample else ""),
                    "%s_name" % prefix: csv_value(spec.name if sample else ""),
                    "%s_status" % prefix: csv_value(sample.get("status")),
                    "%s_quat_w" % prefix: csv_value(sample.get("quat_w")),
                    "%s_quat_x" % prefix: csv_value(sample.get("quat_x")),
                    "%s_quat_y" % prefix: csv_value(sample.get("quat_y")),
                    "%s_quat_z" % prefix: csv_value(sample.get("quat_z")),
                    "%s_acc_x_m_s2" % prefix: csv_value(sample.get("acc_x_m_s2")),
                    "%s_acc_y_m_s2" % prefix: csv_value(sample.get("acc_y_m_s2")),
                    "%s_acc_z_m_s2" % prefix: csv_value(sample.get("acc_z_m_s2")),
                    "%s_gyr_x_rad_s" % prefix: csv_value(sample.get("gyr_x_rad_s")),
                    "%s_gyr_y_rad_s" % prefix: csv_value(sample.get("gyr_y_rad_s")),
                    "%s_gyr_z_rad_s" % prefix: csv_value(sample.get("gyr_z_rad_s")),
                    "%s_mag_x" % prefix: csv_value(sample.get("mag_x")),
                    "%s_mag_y" % prefix: csv_value(sample.get("mag_y")),
                    "%s_mag_z" % prefix: csv_value(sample.get("mag_z")),
                    "%s_pressure_pa" % prefix: csv_value(sample.get("pressure_pa")),
                }
            )
        self._record_writer.writerow(row)
        self._record_file.flush()

    def _close_station(self):
        for callback in list(self.mtw_callbacks.values()):
            try:
                callback.device.removeCallbackHandler(callback)
            except Exception:
                pass
        self.mtw_callbacks = {}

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
        self.master = None

        if self.control:
            try:
                self.control.close()
            except Exception:
                pass
        self.control = None
        self.master_port = None
