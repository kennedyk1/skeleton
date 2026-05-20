#!/usr/bin/env python3
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

from awinda_controller import AwindaController


DEBUG_SUFFIXES = ["B8", "AC", "A5", "A6", "AB", "A9", "AD", "AF", "B3", "A4"]
ARM_SUFFIXES = ["A5", "A6", "AB", "A9", "AD", "AF", "B3", "A4"]
BASELINE = {}
CAPTURES = []


def norm(quat):
    magnitude = math.sqrt(sum(value * value for value in quat))
    return tuple(value / magnitude for value in quat) if magnitude else None


def inverse(quat):
    w, x, y, z = quat
    return (w, -x, -y, -z)


def multiply(left, right):
    lw, lx, ly, lz = left
    rw, rx, ry, rz = right
    return (
        lw * rw - lx * rx - ly * ry - lz * rz,
        lw * rx + lx * rw + ly * rz - lz * ry,
        lw * ry - lx * rz + ly * rw + lz * rx,
        lw * rz + lx * ry - ly * rx + lz * rw,
    )


def euler_degrees(quat):
    w, x, y, z = quat
    sinr_cosp = 2 * (w * x + y * z)
    cosr_cosp = 1 - 2 * (x * x + y * y)
    roll = math.atan2(sinr_cosp, cosr_cosp)

    sinp = 2 * (w * y - z * x)
    pitch = math.copysign(math.pi / 2, sinp) if abs(sinp) >= 1 else math.asin(sinp)

    siny_cosp = 2 * (w * z + x * y)
    cosy_cosp = 1 - 2 * (y * y + z * z)
    yaw = math.atan2(siny_cosp, cosy_cosp)
    return tuple(round(math.degrees(value), 1) for value in (roll, pitch, yaw))


def quat_from_device(device):
    values = [device.get("quat_%s" % axis) for axis in ("w", "x", "y", "z")]
    if any(value is None for value in values):
        return None
    return norm(tuple(float(value) for value in values))


def relevant_rows(payload):
    rows = []
    for device in payload.get("devices", []):
        suffix = str(device.get("suffix", "")).upper()
        if suffix not in DEBUG_SUFFIXES:
            continue
        quat = quat_from_device(device)
        relative = None
        if quat is not None and suffix in BASELINE:
            relative = norm(multiply(quat, inverse(BASELINE[suffix])))
        rows.append(
            {
                "suffix": suffix,
                "tag": device.get("tag"),
                "name": device.get("name"),
                "connected": bool(device.get("connected")),
                "packet_count": device.get("packet_count"),
                "packet_counter": device.get("packet_counter"),
                "rssi_dbm": device.get("rssi_dbm"),
                "quat": quat,
                "rel_euler_deg": euler_degrees(relative) if relative else None,
            }
        )
    rows.sort(key=lambda row: DEBUG_SUFFIXES.index(row["suffix"]))
    return rows


def snapshot_summary(controller):
    payload = controller.snapshot()
    rows = relevant_rows(payload)
    live = [row["suffix"] for row in rows if row["quat"] is not None]
    return {
        "live": live,
        "missing": [suffix for suffix in DEBUG_SUFFIXES if suffix not in live],
        "arms_live": [suffix for suffix in ARM_SUFFIXES if suffix in live],
        "rows": rows,
    }


def capture(controller, label, prep_s, duration_s, baseline=False):
    print("PHASE %s prep=%ss capture=%ss" % (label, prep_s, duration_s), flush=True)
    time.sleep(float(prep_s))

    samples = []
    end = time.monotonic() + float(duration_s)
    while time.monotonic() < end:
        samples.append(snapshot_summary(controller))
        time.sleep(0.1)

    summary = samples[-1] if samples else snapshot_summary(controller)
    if baseline:
        BASELINE.clear()
        for row in summary["rows"]:
            if row["quat"] is not None:
                BASELINE[row["suffix"]] = row["quat"]

    record = {
        "label": label,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "baseline": baseline,
        "live": summary["live"],
        "missing": summary["missing"],
        "rows": summary["rows"],
    }
    CAPTURES.append(record)
    print("CAPTURED " + json.dumps(record, default=list), flush=True)


def main():
    controller = AwindaController("devices.yaml", 25, "auto")
    try:
        print("STARTING", flush=True)
        controller.start(require_all=False)

        deadline = time.monotonic() + 50
        summary = snapshot_summary(controller)
        while time.monotonic() < deadline:
            summary = snapshot_summary(controller)
            if all(suffix in summary["arms_live"] for suffix in ARM_SUFFIXES):
                break
            missing = [suffix for suffix in ARM_SUFFIXES if suffix not in summary["arms_live"]]
            print("WAIT live_arms=%s missing=%s" % (len(summary["arms_live"]), ",".join(missing)), flush=True)
            time.sleep(2)

        missing = [suffix for suffix in ARM_SUFFIXES if suffix not in summary["arms_live"]]
        print("READY " + json.dumps({"arms_live": summary["arms_live"], "missing": missing}), flush=True)
        print("COMMANDS: capture <label> <prep_s> <duration_s> [baseline] | finish", flush=True)

        for line in sys.stdin:
            command = line.strip()
            if not command:
                continue
            if command == "finish":
                out = Path("logs") / ("skeleton_arm_debug_%s.json" % datetime.now().strftime("%Y-%m-%d-%H-%M-%S"))
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(CAPTURES, indent=2, default=list))
                print("FINISHED " + str(out.resolve()), flush=True)
                break
            parts = command.split()
            if parts[0] != "capture" or len(parts) < 4:
                print("UNKNOWN " + command, flush=True)
                continue
            capture(
                controller,
                parts[1],
                float(parts[2]),
                float(parts[3]),
                baseline=len(parts) > 4 and parts[4].lower() == "baseline",
            )
    finally:
        controller.stop()
        print("STOPPED", flush=True)


if __name__ == "__main__":
    main()
