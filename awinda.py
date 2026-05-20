#!/usr/bin/env python3
from datetime import datetime
from html import escape
import math
from pathlib import Path
import time

import pandas as pd
import streamlit as st
import yaml

from awinda_controller import BAUDRATE_OPTIONS, UPDATE_RATE_HZ, AwindaController


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DEVICES_YAML = BASE_DIR / "devices.yaml"
DEFAULT_LOG_DIR = BASE_DIR / "logs"
SENSORS_PLACEMENT_IMAGE = BASE_DIR / "docs" / "sensors_placement.png"
RADIO_CHANNELS = list(range(11, 26))
RECOMMENDED_CHANNELS = {11, 15, 20, 25}
DEVICE_CONFIG_STATE_VERSION = 2


def timestamp_name():
    return datetime.now().strftime("%Y-%m-%d-%H-%M-%S")


def load_config(path):
    data = yaml.safe_load(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError("Invalid YAML root")
    data.setdefault("id_prefix", "")
    data.setdefault("devices", [])
    for device in data["devices"]:
        device["enabled"] = bool(device.get("enabled", True))
    return data


def save_config(path, data, rows):
    by_suffix = {str(row["suffix"]).upper(): row for row in rows}
    cleaned = {"id_prefix": data.get("id_prefix", ""), "devices": []}
    for device in data.get("devices", []):
        suffix = str(device["suffix"]).upper()
        edited = by_suffix.get(suffix, {})
        cleaned["devices"].append(
            {
                "suffix": suffix,
                "tag": str(device["tag"]),
                "name": str(edited.get("name", device["name"])),
                "enabled": bool(edited.get("enabled", device.get("enabled", True))),
            }
        )
    Path(path).write_text(yaml.safe_dump(cleaned, sort_keys=False, allow_unicode=False))


def channel_label(channel):
    return "%s (recommended)" % channel if channel in RECOMMENDED_CHANNELS else str(channel)


def device_config_source(config_path, data):
    parts = [str(Path(config_path).resolve()), str(data.get("id_prefix", ""))]
    for device in data.get("devices", []):
        parts.append(
            "%s:%s:%s:%s"
            % (
                str(device.get("suffix", "")).upper(),
                bool(device.get("enabled", True)),
                str(device.get("tag", "")),
                str(device.get("name", "")),
            )
        )
    return "|".join(parts)


def prepare_device_config_state(config_path, data):
    source = device_config_source(config_path, data)
    same_source = st.session_state.get("device_config_source") == source
    same_version = st.session_state.get("device_config_state_version") == DEVICE_CONFIG_STATE_VERSION
    if same_source and same_version:
        for device in data.get("devices", []):
            suffix = str(device["suffix"]).upper()
            st.session_state.setdefault("device_enabled_%s" % suffix, bool(device.get("enabled", True)))
            st.session_state.setdefault("device_name_%s" % suffix, str(device.get("name", "")))
        return
    for device in data.get("devices", []):
        suffix = str(device["suffix"]).upper()
        st.session_state["device_enabled_%s" % suffix] = bool(device.get("enabled", True))
        st.session_state["device_name_%s" % suffix] = str(device.get("name", ""))
    st.session_state.device_config_source = source
    st.session_state.device_config_state_version = DEVICE_CONFIG_STATE_VERSION


def enabled_count_from_state(rows):
    count = 0
    for row in rows:
        suffix = str(row["suffix"]).upper()
        if bool(st.session_state.get("device_enabled_%s" % suffix, row["enabled"])):
            count += 1
    return count


def collect_device_config_rows(rows):
    collected = []
    for row in rows:
        suffix = str(row["suffix"]).upper()
        collected.append(
            {
                "enabled": bool(st.session_state.get("device_enabled_%s" % suffix, row["enabled"])),
                "suffix": suffix,
                "tag": row["tag"],
                "name": str(st.session_state.get("device_name_%s" % suffix, row["name"])),
            }
        )
    return collected


def monitor_devices_from_config(rows):
    devices = []
    for row in rows:
        devices.append(
            {
                "enabled": bool(row.get("enabled", True)),
                "suffix": str(row.get("suffix", "")).upper(),
                "tag": row.get("tag"),
                "name": row.get("name"),
                "connected": False,
                "alert": None,
                "rssi_dbm": None,
                "rssi_percent": None,
                "battery_percent": None,
                "pressure_pa": None,
            }
        )
    return devices


def render_device_config_cards(rows, disabled):
    edited = []
    css_rules = []
    for row in rows:
        suffix = str(row["suffix"]).upper()
        enabled_key = "device_enabled_%s" % suffix
        enabled = bool(st.session_state.get(enabled_key, row["enabled"]))
        class_name = "st-key-device_card_%s" % suffix
        background = "#ecfdf5" if enabled else "#fff7ed"
        border = "#16a34a" if enabled else "#f97316"
        css_rules.append(
            """
.%s {
    background: %s;
    border: 1px solid %s;
    border-radius: 0.5rem;
    padding: 0.35rem 0.45rem;
}
.%s [data-testid="stTextInput"] {
    max-width: 90%%;
}
"""
            % (class_name, background, border, class_name)
        )
    st.markdown("<style>%s</style>" % "\n".join(css_rules), unsafe_allow_html=True)

    for index in range(0, len(rows), 6):
        columns = st.columns(6)
        for column, row in zip(columns, rows[index : index + 6]):
            suffix = str(row["suffix"]).upper()
            enabled_key = "device_enabled_%s" % suffix
            name_key = "device_name_%s" % suffix
            with column:
                with st.container(key="device_card_%s" % suffix):
                    st.markdown(
                        "<div style='font-size:1.05rem;line-height:1.2;'>"
                        "<b>Device ID:</b> %s<br>"
                        "<b>Tag:</b> %s"
                        "</div>"
                        % (suffix, row["tag"]),
                        unsafe_allow_html=True,
                    )
                    enabled = st.checkbox("Enabled", key=enabled_key, disabled=disabled)
                    name = st.text_input("Name", key=name_key, disabled=disabled, label_visibility="collapsed")

            edited.append(
                {
                    "enabled": bool(st.session_state.get(enabled_key, row["enabled"])),
                    "suffix": suffix,
                    "tag": row["tag"],
                    "name": str(st.session_state.get(name_key, row["name"])),
                }
            )
    return edited


def controller_key(config_path, radio_channel, baudrate):
    return (str(Path(config_path).resolve()), int(radio_channel), str(baudrate))


@st.cache_resource
def controller_store():
    return {"controller": None, "key": None}


def active_controller():
    current = st.session_state.get("controller")
    if current is not None:
        return current
    store = controller_store()
    current = store.get("controller")
    if current is not None:
        st.session_state.controller = current
        st.session_state.controller_key = store.get("key")
    return current


def get_controller(config_path, radio_channel, baudrate):
    key = controller_key(config_path, radio_channel, baudrate)
    store = controller_store()
    current = store.get("controller") or st.session_state.get("controller")
    current_key = store.get("key") or st.session_state.get("controller_key")

    if current is not None and current_key == key:
        st.session_state.controller = current
        st.session_state.controller_key = current_key
        return current

    if current is not None and (current.is_serial_connected or current.is_running or current.is_recording):
        st.session_state.controller = current
        st.session_state.controller_key = current_key
        return current

    if current is not None:
        current.stop()

    controller = AwindaController(config_path, radio_channel, baudrate)
    store["controller"] = controller
    store["key"] = key
    st.session_state.controller = controller
    st.session_state.controller_key = key
    return controller


def controller_running():
    controller = active_controller()
    return bool(controller and controller.is_running)


def controller_serial_connected():
    controller = active_controller()
    return bool(controller and controller.is_serial_connected)


def controller_recording():
    controller = active_controller()
    return bool(controller and controller.is_recording)


def format_alert(alert):
    if alert is None:
        return None
    text = str(alert)
    prefix = ""
    code = text
    if ": " in text:
        prefix, code = text.rsplit(": ", 1)
    messages = {
        "missing_enabled_sensor": "Enabled sensor is not connected",
        "no_data_from_enabled_sensor": "Enabled sensor is connected but no data is being received",
    }
    message = messages.get(code, text)
    return "%s: %s" % (prefix, message) if prefix else message


def safe_text(value):
    if value is None or value == "":
        return "-"
    return escape(str(value))


def compact_number(value, decimals=1):
    if value is None:
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return safe_text(value)
    if number.is_integer():
        return str(int(number))
    return ("%%.%sf" % decimals) % number


def quat_from_device(device):
    values = [device.get("quat_%s" % item) for item in ("w", "x", "y", "z")]
    if any(value is None for value in values):
        return None
    try:
        return quat_normalize(tuple(float(value) for value in values))
    except (TypeError, ValueError):
        return None


def quat_normalize(quat):
    norm = math.sqrt(sum(value * value for value in quat))
    if norm == 0:
        return None
    return tuple(value / norm for value in quat)


def quat_inverse(quat):
    w, x, y, z = quat
    return (w, -x, -y, -z)


def quat_multiply(left, right):
    lw, lx, ly, lz = left
    rw, rx, ry, rz = right
    return (
        lw * rw - lx * rx - ly * ry - lz * rz,
        lw * rx + lx * rw + ly * rz - lz * ry,
        lw * ry - lx * rz + ly * rw + lz * rx,
        lw * rz + lx * ry - ly * rx + lz * rw,
    )


def quat_rotate_vector(quat, vector):
    rotated = quat_multiply(quat_multiply(quat, (0.0, *vector)), quat_inverse(quat))
    return rotated[1], rotated[2], rotated[3]


def quat_to_euler_degrees(quat):
    w, x, y, z = quat
    sinr_cosp = 2 * (w * x + y * z)
    cosr_cosp = 1 - 2 * (x * x + y * y)
    roll = math.atan2(sinr_cosp, cosr_cosp)

    sinp = 2 * (w * y - z * x)
    pitch = math.copysign(math.pi / 2, sinp) if abs(sinp) >= 1 else math.asin(sinp)

    siny_cosp = 2 * (w * z + x * y)
    cosy_cosp = 1 - 2 * (y * y + z * z)
    yaw = math.atan2(siny_cosp, cosy_cosp)
    return math.degrees(roll), math.degrees(pitch), math.degrees(yaw)


def relative_quat(current, reference):
    if current is None or reference is None:
        return None
    return quat_normalize(quat_multiply(current, quat_inverse(reference)))


def project_skeleton_vector(vector, length):
    x, y, z = vector
    return x * length + y * length * 0.25, -z * length + y * length * 0.1


def wifi_icon(color="#334155"):
    return (
        "<svg aria-hidden='true' width='16' height='16' viewBox='0 0 24 24' "
        "fill='none' stroke='%s' stroke-width='2' stroke-linecap='round' stroke-linejoin='round' "
        "style='vertical-align:-0.18rem;margin-right:0.25rem;'>"
        "<path d='M5 13a10 10 0 0 1 14 0'></path>"
        "<path d='M8.5 16.5a5 5 0 0 1 7 0'></path>"
        "<path d='M12 20h.01'></path>"
        "</svg>"
    ) % color


def battery_icon(color="#334155"):
    return (
        "<svg aria-hidden='true' width='16' height='16' viewBox='0 0 24 24' "
        "fill='none' stroke='%s' stroke-width='2' stroke-linecap='round' stroke-linejoin='round' "
        "style='vertical-align:-0.18rem;margin-right:0.25rem;'>"
        "<rect x='2' y='7' width='18' height='10' rx='2' ry='2'></rect>"
        "<path d='M22 11v2'></path>"
        "<path d='M6 11h8'></path>"
        "</svg>"
    ) % color


SKELETON_POINTS = {
    "head": (300, 80),
    "sternum": (300, 145),
    "pelvis": (300, 285),
    "l_shoulder": (220, 145),
    "r_shoulder": (380, 145),
    "l_elbow": (220, 245),
    "r_elbow": (380, 245),
    "l_wrist": (215, 345),
    "r_wrist": (385, 345),
    "l_hand": (212, 390),
    "r_hand": (388, 390),
    "l_hip": (260, 285),
    "r_hip": (340, 285),
    "l_knee": (250, 405),
    "r_knee": (350, 405),
    "l_ankle": (245, 525),
    "r_ankle": (355, 525),
    "l_toe": (210, 550),
    "r_toe": (395, 550),
}


SKELETON_BONES = [
    ("head", "sternum"),
    ("sternum", "pelvis"),
    ("l_shoulder", "r_shoulder"),
    ("sternum", "l_shoulder"),
    ("sternum", "r_shoulder"),
    ("l_shoulder", "l_elbow"),
    ("l_elbow", "l_wrist"),
    ("l_wrist", "l_hand"),
    ("r_shoulder", "r_elbow"),
    ("r_elbow", "r_wrist"),
    ("r_wrist", "r_hand"),
    ("pelvis", "l_hip"),
    ("pelvis", "r_hip"),
    ("l_hip", "l_knee"),
    ("l_knee", "l_ankle"),
    ("l_ankle", "l_toe"),
    ("r_hip", "r_knee"),
    ("r_knee", "r_ankle"),
    ("r_ankle", "r_toe"),
]

SKELETON_SEGMENTS = {
    "HEAD": {"start": "sternum", "vector": (0, 0, 1), "length": 65},
    "STERNUM": {"start": "pelvis", "vector": (0, 0, 1), "length": 140},
    "PELVIS": {"start": "pelvis", "vector": (1, 0, 0), "length": 55},
    "L_SHOULDER": {"start": "l_shoulder", "vector": (-0.4, 0, -1), "length": 45},
    "R_SHOULDER": {"start": "r_shoulder", "vector": (0.4, 0, -1), "length": 45},
    "L_UPPER_ARM": {"start": "l_shoulder", "vector": (0, 0, -1), "length": 100},
    "L_FORE_ARM": {"start": "l_elbow", "vector": (-0.05, 0, -1), "length": 100},
    "L_HAND": {"start": "l_wrist", "vector": (-0.05, 0, -1), "length": 45},
    "R_UPPER_ARM": {"start": "r_shoulder", "vector": (0, 0, -1), "length": 100},
    "R_FORE_ARM": {"start": "r_elbow", "vector": (0.05, 0, -1), "length": 100},
    "R_HAND": {"start": "r_wrist", "vector": (0.05, 0, -1), "length": 45},
    "L_UPPER_LEG": {"start": "l_hip", "vector": (0, 0, -1), "length": 125},
    "L_LOWER_LEG": {"start": "l_knee", "vector": (0, 0, -1), "length": 120},
    "L_FOOT": {"start": "l_ankle", "vector": (-1, 0, -0.15), "length": 55},
    "R_UPPER_LEG": {"start": "r_hip", "vector": (0, 0, -1), "length": 125},
    "R_LOWER_LEG": {"start": "r_knee", "vector": (0, 0, -1), "length": 120},
    "R_FOOT": {"start": "r_ankle", "vector": (1, 0, -0.15), "length": 55},
}

SKELETON_LIMB_CHAINS = {
    "L_ARM": [
        ("L_UPPER_ARM", "l_shoulder", "l_elbow", (0, 0, -1), 100),
        ("L_FORE_ARM", "l_elbow", "l_wrist", (-0.05, 0, -1), 100),
        ("L_HAND", "l_wrist", "l_hand", (-0.05, 0, -1), 45),
    ],
    "R_ARM": [
        ("R_UPPER_ARM", "r_shoulder", "r_elbow", (0, 0, -1), 100),
        ("R_FORE_ARM", "r_elbow", "r_wrist", (0.05, 0, -1), 100),
        ("R_HAND", "r_wrist", "r_hand", (0.05, 0, -1), 45),
    ],
    "L_LEG": [
        ("L_UPPER_LEG", "l_hip", "l_knee", (0, 0, -1), 125),
        ("L_LOWER_LEG", "l_knee", "l_ankle", (0, 0, -1), 120),
        ("L_FOOT", "l_ankle", "l_toe", (-1, 0, -0.15), 55),
    ],
    "R_LEG": [
        ("R_UPPER_LEG", "r_hip", "r_knee", (0, 0, -1), 125),
        ("R_LOWER_LEG", "r_knee", "r_ankle", (0, 0, -1), 120),
        ("R_FOOT", "r_ankle", "r_toe", (1, 0, -0.15), 55),
    ],
}

SKELETON_POINT_DRIVERS = {
    "HEAD": ("sternum", "head", (0, 0, 1), 65),
    "STERNUM": ("pelvis", "sternum", (0, 0, 1), 140),
}


SKELETON_SHOULDER_POINT_DRIVERS = {
    "L_SHOULDER": ("sternum", "l_shoulder", (-1, 0, 0), 80),
    "R_SHOULDER": ("sternum", "r_shoulder", (1, 0, 0), 80),
}


SKELETON_HIP_POINT_DRIVERS = {
    "L_HIP": ("PELVIS", "pelvis", "l_hip", (-1, 0, 0), 40),
    "R_HIP": ("PELVIS", "pelvis", "r_hip", (1, 0, 0), 40),
}

SKELETON_ARM_FORWARD_CALIBRATION = {
    "left": {
        "label": "left arm",
        "tags": {
            "L_UPPER_ARM": (0, 0, -1),
            "L_FORE_ARM": (-0.05, 0, -1),
            "L_HAND": (-0.05, 0, -1),
        },
    },
    "right": {
        "label": "right arm",
        "tags": {
            "R_UPPER_ARM": (0, 0, -1),
            "R_FORE_ARM": (0.05, 0, -1),
            "R_HAND": (0.05, 0, -1),
        },
    },
}



PROP_TAG = "PROP_1"

SENSOR_SUFFIX_TO_BODY_TAG = {
    "B0": "HEAD",
    "B8": "STERNUM",
    "A5": "L_SHOULDER",
    "A6": "L_UPPER_ARM",
    "AB": "L_FORE_ARM",
    "A9": "L_HAND",
    "AD": "R_SHOULDER",
    "AF": "R_UPPER_ARM",
    "B3": "R_FORE_ARM",
    "A4": "R_HAND",
    "AC": "PELVIS",
    "A7": "L_UPPER_LEG",
    "AA": "L_LOWER_LEG",
    "A3": "L_FOOT",
    "AE": "R_UPPER_LEG",
    "A8": "R_LOWER_LEG",
    "B5": "R_FOOT",
    "B4": "PROP_1",
}


def enabled_devices_by_tag(devices):
    return {body_tag_for_device(device): device for device in devices if device.get("enabled")}


def devices_by_tag(devices):
    return {body_tag_for_device(device): device for device in devices}


def body_tag_for_device(device):
    suffix = str(device.get("suffix", "")).upper()
    return SENSOR_SUFFIX_TO_BODY_TAG.get(suffix, str(device.get("tag", "")))


def get_skeleton_payload(fallback_devices):
    if controller_running() or controller_recording():
        return controller.snapshot()
    return {"devices": fallback_devices, "alerts": []}


def calibrate_skeleton_standing_pose(devices):
    calibration = {}
    missing = []
    enabled_count = 0
    for device in devices:
        if not device.get("enabled"):
            continue
        enabled_count += 1
        quat = quat_from_device(device)
        suffix = str(device.get("suffix", "")).upper()
        if quat is None:
            missing.append(suffix)
            continue
        calibration[suffix] = quat
    if not calibration:
        st.error("No live quaternion data available. Start the skeleton stream first.")
        return
    st.session_state.skeleton_calibration = calibration
    st.session_state.skeleton_calibrated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    reset_count = st.session_state.get("skeleton_orientation_reset_count")
    st.session_state.skeleton_calibration_message = (
        "IMU orientation reset completed. Standing calibration completed with %s/%s enabled IMUs."
        % (len(calibration), enabled_count)
        if reset_count
        else "Standing calibration completed with %s/%s enabled IMUs."
        % (len(calibration), enabled_count)
    )
    if missing:
        st.warning("Standing calibration saved, but missing live data for: %s" % ", ".join(missing))
    else:
        st.success("Standing calibration saved.")


def wait_for_skeleton_quaternions(timeout_s=6.0, settle_after_first_s=1.0):
    deadline = time.monotonic() + timeout_s
    first_live_at = None
    payload = controller.snapshot()
    while time.monotonic() < deadline:
        devices = [device for device in payload.get("devices", []) if device.get("enabled")]
        live_count = sum(1 for device in devices if quat_from_device(device) is not None)
        if devices and live_count == len(devices):
            return payload
        if live_count:
            now = time.monotonic()
            if first_live_at is None:
                first_live_at = now
            if now - first_live_at >= settle_after_first_s:
                return payload
        time.sleep(0.2)
        payload = controller.snapshot()
    return payload


def normalize_angle(angle):
    while angle > math.pi:
        angle -= 2 * math.pi
    while angle < -math.pi:
        angle += 2 * math.pi
    return angle


def rotate_vector_xy(vector, angle):
    if not angle:
        return vector
    x, y, z = vector
    cos_angle = math.cos(angle)
    sin_angle = math.sin(angle)
    return (
        x * cos_angle - y * sin_angle,
        x * sin_angle + y * cos_angle,
        z,
    )


def arm_forward_pose_corrections(side, payload):
    calibration = st.session_state.get("skeleton_calibration", {})
    config = SKELETON_ARM_FORWARD_CALIBRATION[side]
    tagged_devices = devices_by_tag(payload.get("devices", []))
    corrections = {}
    warnings = []

    for tag, rest_vector in config["tags"].items():
        device = tagged_devices.get(tag)
        if not device:
            warnings.append("%s not found" % tag)
            continue
        suffix = str(device.get("suffix", "")).upper()
        reference = calibration.get(suffix)
        current = quat_from_device(device)
        rel = relative_quat(current, reference)
        if rel is None:
            warnings.append("%s has no calibrated quaternion" % suffix)
            continue

        transformed = quat_rotate_vector(rel, rest_vector)
        horizontal = math.sqrt(transformed[0] * transformed[0] + transformed[1] * transformed[1])
        if horizontal < 0.25:
            warnings.append("%s did not move enough during %s forward pose" % (suffix, config["label"]))
            continue

        observed_angle = math.atan2(transformed[1], transformed[0])
        corrections[tag] = normalize_angle((math.pi / 2) - observed_angle)

    return corrections, warnings


def apply_arm_forward_calibration(left_payload, right_payload):
    corrections = {}
    warnings = []
    left_corrections, left_warnings = arm_forward_pose_corrections("left", left_payload)
    right_corrections, right_warnings = arm_forward_pose_corrections("right", right_payload)
    corrections.update(left_corrections)
    corrections.update(right_corrections)
    warnings.extend(left_warnings)
    warnings.extend(right_warnings)
    st.session_state.skeleton_arm_yaw_corrections = corrections
    st.session_state.skeleton_arm_calibration_warnings = warnings
    return corrections, warnings


def countdown_pose(message, seconds, countdown_placeholder):
    if countdown_placeholder is None:
        time.sleep(seconds)
        return
    for remaining in range(seconds, 0, -1):
        countdown_placeholder.info("%s Capturing in %s s..." % (message, remaining))
        time.sleep(1)


def start_skeleton_stream_with_standing_pose(countdown_placeholder=None):
    if controller_recording():
        raise RuntimeError("Stop recording before calibrating Skeleton View.")
    was_running = controller_running() or controller_recording()
    st.session_state.pop("skeleton_calibration", None)
    st.session_state.pop("skeleton_calibrated_at", None)
    st.session_state.pop("skeleton_calibration_message", None)
    st.session_state.pop("skeleton_orientation_reset_count", None)
    st.session_state.pop("skeleton_arm_yaw_corrections", None)
    st.session_state.pop("skeleton_arm_calibration_warnings", None)
    if not was_running:
        controller.start(require_all=False)

    countdown_pose("Stand upright with both arms down.", 5, countdown_placeholder)

    if countdown_placeholder is not None:
        countdown_placeholder.info("Resetting all enabled IMUs...")
    reset_suffixes = controller.reset_enabled_orientations()
    st.session_state.skeleton_orientation_reset_count = len(reset_suffixes)

    if countdown_placeholder is not None:
        countdown_placeholder.info("Reading calibrated standing pose...")
    payload = wait_for_skeleton_quaternions(timeout_s=6.0, settle_after_first_s=1.0)
    st.session_state.skeleton_stream_active = True
    st.session_state.skeleton_started_controller = not was_running
    calibrate_skeleton_standing_pose(payload.get("devices", []))

    countdown_pose("Extend only the LEFT arm forward. Keep the right arm down.", 5, countdown_placeholder)
    left_forward_payload = wait_for_skeleton_quaternions(timeout_s=4.0, settle_after_first_s=0.8)

    countdown_pose("Extend only the RIGHT arm forward. Keep the left arm down.", 5, countdown_placeholder)
    right_forward_payload = wait_for_skeleton_quaternions(timeout_s=4.0, settle_after_first_s=0.8)

    corrections, warnings = apply_arm_forward_calibration(left_forward_payload, right_forward_payload)
    correction_count = len(corrections)
    st.session_state.skeleton_calibration_message = (
        "%s Arm axis calibration completed with %s segment corrections."
        % (st.session_state.get("skeleton_calibration_message", ""), correction_count)
    ).strip()
    if warnings:
        st.session_state.skeleton_calibration_message += " Check warnings in Skeleton status."
    if countdown_placeholder is not None:
        countdown_placeholder.success(st.session_state.get("skeleton_calibration_message", "Calibration completed."))


def stop_skeleton_stream():
    if st.session_state.get("skeleton_started_controller") and not controller_recording():
        controller.stop()
    st.session_state.pop("skeleton_calibration", None)
    st.session_state.pop("skeleton_calibrated_at", None)
    st.session_state.pop("skeleton_calibration_message", None)
    st.session_state.pop("skeleton_orientation_reset_count", None)
    st.session_state.pop("skeleton_arm_yaw_corrections", None)
    st.session_state.pop("skeleton_arm_calibration_warnings", None)
    st.session_state.skeleton_stream_active = False
    st.session_state.skeleton_started_controller = False


def skeleton_line(start, end, color="#94a3b8", width=7, opacity=1.0, dash=""):
    dash_attr = " stroke-dasharray='%s'" % dash if dash else ""
    return (
        "<line x1='%.1f' y1='%.1f' x2='%.1f' y2='%.1f' "
        "stroke='%s' stroke-width='%s' stroke-linecap='round' opacity='%.2f'%s />"
        % (start[0], start[1], end[0], end[1], color, width, opacity, dash_attr)
    )


def skeleton_circle(point, radius=5, color="#64748b", opacity=1.0):
    return "<circle cx='%.1f' cy='%.1f' r='%s' fill='%s' opacity='%.2f' />" % (
        point[0],
        point[1],
        radius,
        color,
        opacity,
    )


def skeleton_text(point, text, color="#0f172a"):
    return (
        "<text x='%.1f' y='%.1f' font-size='12' font-family='sans-serif' "
        "fill='%s' text-anchor='middle'>%s</text>"
        % (point[0], point[1], color, safe_text(text))
    )


def skeleton_segment_relatives(tagged_devices, calibration):
    relatives = {}
    for tag, device in tagged_devices.items():
        if not device.get("enabled"):
            continue
        suffix = str(device.get("suffix", "")).upper()
        current = quat_from_device(device)
        reference = calibration.get(suffix)
        rel = relative_quat(current, reference)
        relatives[tag] = {
            "suffix": suffix,
            "rel": rel,
            "pose": rel or current,
            "live": current is not None,
            "calibrated": reference is not None,
        }
    return relatives


def segment_end_point(start, vector, length, rel, tag=None):
    transformed = quat_rotate_vector(rel, vector) if rel else vector
    correction = st.session_state.get("skeleton_arm_yaw_corrections", {}).get(tag)
    if correction is not None:
        transformed = rotate_vector_xy(transformed, correction)
    dx, dy = project_skeleton_vector(transformed, length)
    return start[0] + dx, start[1] + dy


def compute_skeleton_pose_points(relatives):
    points = dict(SKELETON_POINTS)

    for tag, (start_key, end_key, vector, length) in SKELETON_POINT_DRIVERS.items():
        pose = relatives.get(tag, {}).get("pose")
        if pose:
            points[end_key] = segment_end_point(points[start_key], vector, length, pose)

    sternum_pose = relatives.get("STERNUM", {}).get("pose")
    for tag, (start_key, end_key, vector, length) in SKELETON_SHOULDER_POINT_DRIVERS.items():
        pose = relatives.get(tag, {}).get("pose") or sternum_pose
        if pose:
            points[end_key] = segment_end_point(points[start_key], vector, length, pose)

    for _, (driver_tag, start_key, end_key, vector, length) in SKELETON_HIP_POINT_DRIVERS.items():
        pose = relatives.get(driver_tag, {}).get("pose")
        if pose:
            points[end_key] = segment_end_point(points[start_key], vector, length, pose)

    for chain in SKELETON_LIMB_CHAINS.values():
        inherited_pose = None
        for tag, start_key, end_key, vector, length in chain:
            own_pose = relatives.get(tag, {}).get("pose")
            active_pose = own_pose or inherited_pose
            if active_pose:
                points[end_key] = segment_end_point(
                    points[start_key],
                    vector,
                    length,
                    active_pose,
                    tag=tag if own_pose else None,
                )
            if own_pose:
                inherited_pose = own_pose
    return points


def draw_active_limb_chains(parts, points, relatives):
    for chain in SKELETON_LIMB_CHAINS.values():
        inherited = None
        for tag, start_key, end_key, vector, length in chain:
            own_pose = relatives.get(tag, {}).get("pose")
            calibrated = relatives.get(tag, {}).get("calibrated")
            suffix = relatives.get(tag, {}).get("suffix")
            active = own_pose or inherited
            if active:
                color = "#16a34a" if own_pose and calibrated else "#f97316" if own_pose else "#0ea5e9"
                width = 12 if own_pose else 9
                opacity = 0.95 if own_pose else 0.75
                parts.append(skeleton_line(points[start_key], points[end_key], color, width, opacity))
                if own_pose and suffix:
                    label_point = (
                        (points[start_key][0] + points[end_key][0]) / 2,
                        (points[start_key][1] + points[end_key][1]) / 2 - 10,
                    )
                    parts.append(skeleton_text(label_point, suffix, "#dc2626"))
            if own_pose:
                inherited = own_pose


def draw_active_core_segments(parts, points, relatives):
    for tag, (start_key, end_key, vector, length) in SKELETON_POINT_DRIVERS.items():
        pose = relatives.get(tag, {}).get("pose")
        calibrated = relatives.get(tag, {}).get("calibrated")
        suffix = relatives.get(tag, {}).get("suffix")
        if not pose:
            continue
        color = "#16a34a" if calibrated else "#f97316"
        parts.append(skeleton_line(points[start_key], points[end_key], color, 12, 0.95))
        if suffix:
            label_point = (
                (points[start_key][0] + points[end_key][0]) / 2,
                (points[start_key][1] + points[end_key][1]) / 2 - 10,
            )
            parts.append(skeleton_text(label_point, suffix, "#dc2626"))


def draw_active_shoulder_segments(parts, points, relatives):
    sternum_pose = relatives.get("STERNUM", {}).get("pose")
    for tag, (start_key, end_key, vector, length) in SKELETON_SHOULDER_POINT_DRIVERS.items():
        own_pose = relatives.get(tag, {}).get("pose")
        pose = own_pose or sternum_pose
        calibrated = relatives.get(tag, {}).get("calibrated")
        suffix = relatives.get(tag, {}).get("suffix")
        if not pose:
            continue
        color = "#16a34a" if own_pose and calibrated else "#f97316" if own_pose else "#0ea5e9"
        width = 12 if own_pose else 9
        opacity = 0.95 if own_pose else 0.75
        parts.append(skeleton_line(points[start_key], points[end_key], color, width, opacity))
        if own_pose and suffix:
            label_point = (
                (points[start_key][0] + points[end_key][0]) / 2,
                (points[start_key][1] + points[end_key][1]) / 2 - 10,
            )
            parts.append(skeleton_text(label_point, suffix, "#dc2626"))


def draw_active_hip_segments(parts, points, relatives):
    pelvis_info = relatives.get("PELVIS", {})
    pose = pelvis_info.get("pose")
    if not pose:
        return
    calibrated = pelvis_info.get("calibrated")
    suffix = pelvis_info.get("suffix")
    color = "#16a34a" if calibrated else "#f97316"
    for _, (driver_tag, start_key, end_key, vector, length) in SKELETON_HIP_POINT_DRIVERS.items():
        parts.append(skeleton_line(points[start_key], points[end_key], color, 12, 0.95))
    if suffix:
        parts.append(skeleton_text((points["pelvis"][0], points["pelvis"][1] - 12), suffix, "#dc2626"))


def draw_prop_object(parts, tagged_devices, relatives):
    device = tagged_devices.get(PROP_TAG)
    info = relatives.get(PROP_TAG, {})
    rel = info.get("pose")
    calibrated = info.get("calibrated")
    enabled = bool(device and device.get("enabled"))
    live = bool(info.get("live"))
    color = "#16a34a" if rel and calibrated else "#f97316" if rel or enabled else "#94a3b8"
    fill = "#ecfdf5" if rel and calibrated else "#fff7ed" if rel or enabled else "#f1f5f9"
    status = "calibrated" if rel and calibrated else "live" if rel else "disabled" if not enabled else "waiting"
    suffix = safe_text(device.get("suffix") if device else "B4")
    if rel:
        angle_x, angle_y, angle_z = quat_to_euler_degrees(rel)
        angle_text = "X %.1f deg  Y %.1f deg  Z %.1f deg" % (angle_x, angle_y, angle_z)
        yaw = angle_z
    else:
        angle_text = "X - deg  Y - deg  Z - deg"
        yaw = 0
    parts.append(
        "<g>"
        "<rect x='438' y='4' width='160' height='132' rx='8' fill='%s' stroke='%s' stroke-width='1.5' />"
        "<text x='518' y='27' font-size='14' font-family='sans-serif' font-weight='700' fill='#0f172a' text-anchor='middle'>PROP</text>"
        "<text x='518' y='45' font-size='11' font-family='sans-serif' fill='#dc2626' font-weight='700' text-anchor='middle'>%s · %s</text>"
        "<g transform='rotate(%.1f 518 84)'>"
        "<polygon points='490,73 519,57 546,73 518,89' fill='#ffffff' stroke='%s' stroke-width='1.7' />"
        "<polygon points='490,73 518,89 518,119 490,103' fill='%s' stroke='%s' stroke-width='1.7' />"
        "<polygon points='546,73 518,89 518,119 546,103' fill='%s' stroke='%s' stroke-width='1.7' />"
        "<line x1='518' y1='89' x2='554' y2='89' stroke='%s' stroke-width='3' stroke-linecap='round' />"
        "</g>"
        "<text x='518' y='128' font-size='10.5' font-family='monospace' fill='#0f172a' text-anchor='middle'>%s</text>"
        "</g>"
        % (
            fill,
            color,
            suffix,
            safe_text(status),
            yaw,
            color,
            fill,
            color,
            "#dbeafe" if rel else fill,
            color,
            color,
            safe_text(angle_text),
        )
    )


def render_skeleton_svg(devices):
    all_tagged_devices = devices_by_tag(devices)
    calibration = st.session_state.get("skeleton_calibration", {})
    relatives = skeleton_segment_relatives(all_tagged_devices, calibration)
    pose_points = compute_skeleton_pose_points(relatives)
    parts = [
        "<div style='border:1px solid #cbd5e1;border-radius:0.5rem;background:#f8fafc;padding:0.75rem;'>",
        "<svg viewBox='0 0 600 610' width='100%' style='max-height:72vh;'>",
        "<rect x='0' y='0' width='600' height='610' fill='#f8fafc' />",
    ]
    for start_key, end_key in SKELETON_BONES:
        parts.append(skeleton_line(SKELETON_POINTS[start_key], SKELETON_POINTS[end_key], "#e2e8f0", 6, 0.7, "7 8"))
    for start_key, end_key in SKELETON_BONES:
        parts.append(skeleton_line(pose_points[start_key], pose_points[end_key], "#cbd5e1", 8, 0.9))
    for point in pose_points.values():
        parts.append(skeleton_circle(point, 4, "#94a3b8", 0.8))

    draw_active_core_segments(parts, pose_points, relatives)
    draw_active_shoulder_segments(parts, pose_points, relatives)
    draw_active_hip_segments(parts, pose_points, relatives)
    draw_active_limb_chains(parts, pose_points, relatives)
    draw_prop_object(parts, all_tagged_devices, relatives)

    parts.extend(["</svg>", "</div>"])
    st.markdown("\n".join(parts), unsafe_allow_html=True)


def render_skeleton_status(devices):
    rows = []
    calibration = st.session_state.get("skeleton_calibration", {})
    arm_corrections = st.session_state.get("skeleton_arm_yaw_corrections", {})
    for device in devices:
        if not device.get("enabled"):
            continue
        suffix = str(device.get("suffix", "")).upper()
        body_segment = body_tag_for_device(device)
        correction = arm_corrections.get(body_segment)
        rows.append(
            {
                "suffix": suffix,
                "tag": device.get("tag"),
                "body_segment": body_segment,
                "name": device.get("name"),
                "live_quaternion": quat_from_device(device) is not None,
                "standing_calibrated": suffix in calibration,
                "arm_axis_correction_deg": round(math.degrees(correction), 1) if correction is not None else None,
            }
        )
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)


def render_skeleton_summary(devices):
    enabled_devices = [device for device in devices if device.get("enabled")]
    live_count = sum(1 for device in enabled_devices if quat_from_device(device) is not None)
    calibration = st.session_state.get("skeleton_calibration", {})
    calibrated_count = sum(
        1 for device in enabled_devices if str(device.get("suffix", "")).upper() in calibration
    )
    if not enabled_devices:
        st.warning("No enabled IMUs configured for Skeleton View.")
        return
    if live_count == 0:
        st.warning("Skeleton stream has enabled IMUs, but no live quaternion data yet.")
    elif calibrated_count == 0:
        st.warning(
            "%s/%s enabled IMUs have live quaternion data, but standing pose is not calibrated. "
            "Segments are shown in orange using absolute orientation."
            % (live_count, len(enabled_devices))
        )
    else:
        st.caption(
            "%s/%s enabled IMUs have live quaternion data. %s/%s are standing-pose calibrated."
            % (live_count, len(enabled_devices), calibrated_count, len(enabled_devices))
        )
    warnings = st.session_state.get("skeleton_arm_calibration_warnings", [])
    if warnings:
        st.warning("Arm calibration warnings: %s" % "; ".join(warnings))


def render_sensor_grid(devices):
    enabled_devices = [device for device in devices if device.get("enabled")]
    if not enabled_devices:
        st.info("No device data yet.")
        return
    css_rules = []
    for device in enabled_devices:
        suffix = str(device.get("suffix", "")).upper()
        connected = bool(device.get("connected"))
        alert = device.get("alert")
        background = "#ecfdf5" if connected else "#fff7ed"
        border = "#16a34a" if connected else "#f97316"
        if alert:
            background = "#fef2f2"
            border = "#dc2626"
        css_rules.append(
            """
.st-key-sensor_card_%s {
    background: %s;
    border: 1px solid %s;
    border-radius: 0.5rem;
    min-height: 10.5rem;
    padding: 0.75rem 0.55rem;
}
"""
            % (suffix, background, border)
        )
    st.markdown("<style>%s</style>" % "\n".join(css_rules), unsafe_allow_html=True)

    for index in range(0, len(enabled_devices), 6):
        columns = st.columns(6)
        for column, device in zip(columns, enabled_devices[index : index + 6]):
            enabled = bool(device.get("enabled"))
            connected = bool(device.get("connected"))
            alert = device.get("alert")
            status = "Connected" if connected else "Missing" if enabled else "Disabled"
            color = "#16a34a" if connected else "#f97316" if enabled else "#64748b"
            if alert:
                status = "Alert"
                color = "#dc2626"

            rssi = compact_number(device.get("rssi_dbm"), decimals=0)
            rssi_pct = compact_number(device.get("rssi_percent"), decimals=1)
            battery = compact_number(device.get("battery_percent"), decimals=0)
            pressure = compact_number(device.get("pressure_pa"), decimals=1)
            alert_text = format_alert(alert) if alert else ""

            with column:
                with st.container(key="sensor_card_%s" % str(device.get("suffix", "")).upper()):
                    st.markdown(
                        """
<div style="font-size:0.86rem;line-height:1.2;">
  <div style="font-size:1.05rem;">
    <b>Device ID:</b> %(suffix)s<br>
    <b>Tag:</b> %(tag)s
  </div>
  <div style="font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:0.25rem;">%(name)s</div>
  <div style="font-weight:700;color:%(color)s;">%(status)s</div>
  <div>%(wifi_icon)sRSSI: %(rssi)s dBm / %(rssi_pct)s%%</div>
  <div>%(battery_icon)sBattery: %(battery)s%%</div>
  <div>Pressure: %(pressure)s Pa</div>
  %(alert)s
</div>
"""
                        % {
                            "name": safe_text(device.get("name")),
                            "suffix": safe_text(device.get("suffix")),
                            "tag": safe_text(device.get("tag")),
                            "status": safe_text(status),
                            "color": color,
                            "rssi": safe_text(rssi),
                            "rssi_pct": safe_text(rssi_pct),
                            "battery": safe_text(battery),
                            "pressure": safe_text(pressure),
                            "wifi_icon": wifi_icon(color),
                            "battery_icon": battery_icon(color),
                            "alert": (
                                "<div style='color:#dc2626;'>%s</div>" % safe_text(alert_text)
                                if alert_text
                                else ""
                            ),
                        },
                        unsafe_allow_html=True,
                    )


def render_telemetry_table(devices):
    if not devices:
        st.info("No telemetry yet.")
        return
    rows = []
    for device in devices:
        if not device.get("enabled"):
            continue
        rows.append(
            {
                "connected": bool(device.get("connected")),
                "suffix": device.get("suffix"),
                "tag": device.get("tag"),
                "name": device.get("name"),
                "device_id": device.get("device_id"),
                "packet_counter": device.get("packet_counter"),
                "quat_w": device.get("quat_w"),
                "quat_x": device.get("quat_x"),
                "quat_y": device.get("quat_y"),
                "quat_z": device.get("quat_z"),
                "acc_x": device.get("acc_x_m_s2"),
                "acc_y": device.get("acc_y_m_s2"),
                "acc_z": device.get("acc_z_m_s2"),
                "gyr_x": device.get("gyr_x_rad_s"),
                "gyr_y": device.get("gyr_y_rad_s"),
                "gyr_z": device.get("gyr_z_rad_s"),
                "mag_x": device.get("mag_x"),
                "mag_y": device.get("mag_y"),
                "mag_z": device.get("mag_z"),
                "pressure_pa": device.get("pressure_pa"),
                "rssi_dbm": device.get("rssi_dbm"),
                "alert": format_alert(device.get("alert")) if device.get("alert") else None,
            }
        )
    st.dataframe(
        pd.DataFrame(rows),
        hide_index=True,
        use_container_width=True,
        column_config={
            "connected": st.column_config.CheckboxColumn("connected"),
            "packet_counter": st.column_config.NumberColumn("packet counter", format="%d"),
            "quat_w": st.column_config.NumberColumn("q w", format="%.5f"),
            "quat_x": st.column_config.NumberColumn("q x", format="%.5f"),
            "quat_y": st.column_config.NumberColumn("q y", format="%.5f"),
            "quat_z": st.column_config.NumberColumn("q z", format="%.5f"),
            "acc_x": st.column_config.NumberColumn("acc x", format="%.5f"),
            "acc_y": st.column_config.NumberColumn("acc y", format="%.5f"),
            "acc_z": st.column_config.NumberColumn("acc z", format="%.5f"),
            "gyr_x": st.column_config.NumberColumn("gyr x", format="%.5f"),
            "gyr_y": st.column_config.NumberColumn("gyr y", format="%.5f"),
            "gyr_z": st.column_config.NumberColumn("gyr z", format="%.5f"),
            "mag_x": st.column_config.NumberColumn("mag x", format="%.5f"),
            "mag_y": st.column_config.NumberColumn("mag y", format="%.5f"),
            "mag_z": st.column_config.NumberColumn("mag z", format="%.5f"),
            "pressure_pa": st.column_config.NumberColumn("pressure Pa", format="%.1f"),
            "rssi_dbm": st.column_config.NumberColumn("RSSI dBm", format="%.0f"),
        },
    )


def render_station(payload):
    station = payload.get("station")
    if not station:
        return
    st.caption(
        "Station %s · %s · %s · baud %s · channel %s · %s Hz"
        % (
            station.get("device_id"),
            station.get("product_code"),
            station.get("port"),
            station.get("baudrate"),
            station.get("radio_channel"),
            station.get("update_rate_hz"),
        )
    )


def render_alerts(payload):
    for alert in payload.get("alerts", []):
        st.error(format_alert(alert))


@st.dialog("Preview Sensors Placement", width="large")
def show_sensors_placement_dialog():
    if SENSORS_PLACEMENT_IMAGE.exists():
        st.image(str(SENSORS_PLACEMENT_IMAGE), use_container_width=True)
    else:
        st.error("Image not found: %s" % SENSORS_PLACEMENT_IMAGE)


st.set_page_config(page_title="Uni-Greifswald Awinda Control", layout="wide")
st.title("Uni-Greifswald Awinda Control")

config_path = st.sidebar.text_input("devices.yaml", value=str(DEFAULT_DEVICES_YAML), disabled=controller_serial_connected())
config = load_config(config_path)

st.sidebar.subheader("Connection")
radio_channel = st.sidebar.selectbox(
    "Radio channel",
    RADIO_CHANNELS,
    index=RADIO_CHANNELS.index(25),
    format_func=channel_label,
    disabled=controller_serial_connected(),
)
baudrate = st.sidebar.selectbox("Baudrate", BAUDRATE_OPTIONS, index=0, disabled=controller_serial_connected())
st.sidebar.metric("Update rate", "%s Hz" % UPDATE_RATE_HZ)

controller = get_controller(config_path, radio_channel, baudrate)

st.sidebar.divider()
serial_connected = controller_serial_connected()
serial_button_label = "Disconnect serial port" if serial_connected else "Connect serial port"
if st.sidebar.button(serial_button_label, disabled=controller_recording(), use_container_width=True):
    try:
        if serial_connected:
            controller.disconnect_serial_port()
        else:
            controller.connect_serial_port()
        st.session_state.cards_payload = None
        st.session_state.telemetry_payload = None
        st.rerun()
    except Exception as exc:
        st.session_state.cards_payload = None
        st.session_state.telemetry_payload = None
        st.sidebar.error(str(exc))

serial_connected = controller_serial_connected()
if serial_connected:
    st.sidebar.success("Serial port connected")
    if controller_recording():
        st.sidebar.info("Recording is running. Stop recording before changing the serial connection.")
else:
    st.sidebar.caption("Serial port disconnected")

st.sidebar.subheader("Logs")
log_dir = st.sidebar.text_input("Log folder", value=str(DEFAULT_LOG_DIR))
if "log_name" not in st.session_state:
    st.session_state.log_name = timestamp_name()
log_name = st.sidebar.text_input("CSV file name", key="log_name", placeholder=timestamp_name())

rows = [
    {
        "enabled": bool(device.get("enabled", True)),
        "suffix": device["suffix"],
        "tag": device["tag"],
        "name": device["name"],
    }
    for device in config["devices"]
]

prepare_device_config_state(config_path, config)
configured_monitor_devices = monitor_devices_from_config(rows)

device_config_tab, live_data_tab, skeleton_tab = st.tabs(["Device Configuration", "Live Data", "Skeleton View"])

with device_config_tab:
    st.subheader("Device Configuration")
    left, right = st.columns([1, 3])
    with left:
        if st.button("Save devices.yaml", disabled=controller_serial_connected()):
            edited_rows = collect_device_config_rows(rows)
            save_config(config_path, config, edited_rows)
            st.success("devices.yaml saved")
            st.rerun()
    with right:
        if controller_serial_connected():
            st.caption("Disconnect the serial port before editing devices.yaml or connection settings.")
    if st.button("Preview Sensors Placement"):
        show_sensors_placement_dialog()
    enabled_count = enabled_count_from_state(rows)
    st.markdown(
        "<div style='text-align:center;color:#64748b;font-size:0.95rem;margin:0.35rem 0 0.7rem;'>"
        "%s enabled sensors. Enabled sensors are required and will be recorded."
        "</div>"
        % enabled_count,
        unsafe_allow_html=True,
    )
    render_device_config_cards(rows, disabled=controller_serial_connected())


@st.fragment(run_every="3s")
def cards_fragment():
    st.markdown("#### Sensor Cards")
    if controller_recording():
        payload = st.session_state.get("cards_payload")
        if payload:
            render_station(payload)
            render_alerts(payload)
            render_sensor_grid(payload.get("devices", []))
        else:
            render_sensor_grid(configured_monitor_devices)
        return
    if controller_running():
        payload = controller.snapshot()
        st.session_state.cards_payload = payload
        render_station(payload)
        render_alerts(payload)
        render_sensor_grid(payload.get("devices", []))
        return
    payload = st.session_state.get("cards_payload")
    if payload:
        render_station(payload)
        render_sensor_grid(payload.get("devices", []))
    else:
        render_sensor_grid(configured_monitor_devices)


@st.fragment(run_every="1s")
def telemetry_fragment():
    st.markdown("#### MTw Telemetry")
    if controller_recording():
        payload = controller.snapshot()
        st.session_state.telemetry_payload = payload
        render_telemetry_table(payload.get("devices", []))
        return

    payload = st.session_state.get("telemetry_payload")
    if payload:
        render_telemetry_table(payload.get("devices", []))
    else:
        st.info("MTw telemetry updates only while recording.")


@st.fragment(run_every=0.2)
def skeleton_fragment():
    payload = get_skeleton_payload(configured_monitor_devices)
    if payload.get("alerts"):
        render_alerts(payload)
    render_skeleton_summary(payload.get("devices", []))
    render_skeleton_svg(payload.get("devices", []))
    render_skeleton_status(payload.get("devices", []))


with live_data_tab:
    st.subheader("Monitor")
    if controller_recording():
        st.info("Recording running. Live cards are paused; MTw telemetry updates every 1 s.")
    elif controller_running():
        st.success("Serial port connected. Sensor cards update every 3 s.")
    elif controller_serial_connected():
        st.success("Serial port connected. Data acquisition starts when recording starts.")
    else:
        st.caption("Serial port disconnected.")

    cards_fragment()
    telemetry_fragment()

    st.subheader("Recording")
    recording = controller_recording()
    imu_reset_on_record = st.checkbox("IMU reset on record", value=True, disabled=recording)
    button_color = "#dc2626" if recording else "#16a34a"
    st.markdown(
        """<style>
div[data-testid="stButton"] button[kind="primary"] {
    background-color: %(button_color)s;
    border-color: %(button_color)s;
    color: white;
}
</style>
"""
        % {"button_color": button_color},
        unsafe_allow_html=True,
    )

    if st.button("Stop recording" if recording else "Start recording", type="primary"):
        try:
            if recording:
                controller.stop_recording()
                st.success("Recording stopped")
            else:
                controller.start_recording(log_dir, log_name, imu_reset_on_record=imu_reset_on_record)
                st.success("Recording started")
            st.rerun()
        except Exception as exc:
            st.error(str(exc))

    if controller_recording():
        st.success("Recording CSV since %s" % controller.recording_started_at)
        st.code(controller.recording_path or "")
    else:
        path = controller.recording_path
        if path:
            st.caption("Last CSV recording")
            st.code(path)


with skeleton_tab:
    st.subheader("Skeleton View")
    st.info(
        "Before clicking Start Skeleton Stream, the person must stand upright with arms down along "
        "the body. Then follow the prompts: left arm forward, then right arm forward. "
        "These poses calibrate the arm axes for a more natural 2D skeleton."
    )

    if st.session_state.get("skeleton_stream_active") and not controller_running() and not controller_recording():
        st.session_state.skeleton_stream_active = False
        st.session_state.skeleton_started_controller = False

    skeleton_active = bool(st.session_state.get("skeleton_stream_active")) and (
        controller_running() or controller_recording()
    )
    skeleton_button_label = "Stop Skeleton Stream" if skeleton_active else "Start Skeleton Stream"

    control_left, control_right = st.columns([1, 3])
    with control_left:
        if st.button(skeleton_button_label, disabled=controller_recording(), use_container_width=True):
            try:
                if skeleton_active:
                    stop_skeleton_stream()
                else:
                    countdown_placeholder = st.empty()
                    with st.spinner("Starting stream and guided calibration..."):
                        start_skeleton_stream_with_standing_pose(countdown_placeholder)
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    with control_right:
        calibrated_at = st.session_state.get("skeleton_calibrated_at")
        calibration_message = st.session_state.get("skeleton_calibration_message")
        if skeleton_active:
            st.success("Skeleton stream active")
        if calibration_message:
            st.success(calibration_message)
        if calibrated_at:
            st.caption("Skeleton calibrated at %s" % calibrated_at)
        else:
            st.caption("No skeleton calibration yet. Start the stream and follow the pose prompts.")

    skeleton_fragment()
