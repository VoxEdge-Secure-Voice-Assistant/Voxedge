"""
ESP32 USB Serial Bridge for VoxEdge.

Polls the VoxEdge FastAPI backend (`GET /devices`) and forwards any state
changes to the ESP32 over USB serial using `<device_id>:<ON|OFF>\n`.

Usage:
    .venv311\Scripts\python.exe esp32_bridge.py --port COM3
    .venv311\Scripts\python.exe esp32_bridge.py   # auto-detects ESP32 COM port
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

import serial
from serial.tools import list_ports

DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
POLL_INTERVAL_SECONDS = 0.3
SUPPORTED_DEVICES = {"bedroom_light", "living_room_light", "fan"}


def detect_esp32_port() -> str:
    """Find the most likely ESP32 USB-UART COM port, or exit with a clear list."""
    ports = list(list_ports.comports())
    if not ports:
        print("[bridge] No serial COM ports found. Is the ESP32 plugged in?")
        sys.exit(1)

    preferred_keywords = ("cp210", "ch340", "ch910", "ftdi", "silicon labs", "uart", "usb")
    matches = [
        p for p in ports
        if any(kw in (p.description or "").lower() for kw in preferred_keywords)
    ]

    if len(matches) == 1:
        print(f"[bridge] Auto-detected ESP32 on {matches[0].device} ({matches[0].description})")
        return matches[0].device

    if len(ports) == 1:
        print(f"[bridge] Using only available port: {ports[0].device} ({ports[0].description})")
        return ports[0].device

    print("[bridge] Multiple COM ports found. Re-run with --port COMx:")
    for p in ports:
        print(f"  - {p.device}: {p.description}")
    sys.exit(1)


def fetch_device_states(backend_url: str) -> dict[str, str] | None:
    """Poll VoxEdge `/devices` and return a map of `{device_id: state}`."""
    url = f"{backend_url.rstrip('/')}/devices"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        devices = payload.get("devices", [])
        return {
            d["id"]: str(d["state"]).upper()
            for d in devices
            if d.get("id") in SUPPORTED_DEVICES
        }
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        print(f"[bridge] Waiting for backend at {backend_url} ({exc})")
        return None


def send_to_esp32(ser: serial.Serial, device_id: str, state: str) -> str:
    """Send `<device_id>:<ON|OFF>` over serial and read the ESP32 reply."""
    payload = f"{device_id}:{state}\n".encode("utf-8")
    ser.write(payload)
    ser.flush()
    reply = ser.readline().decode("utf-8", errors="replace").strip()
    return reply


def run_bridge(port: str, backend_url: str, baudrate: int) -> None:
    """Connect to the ESP32 and keep hardware states synced with VoxEdge."""
    print(f"[bridge] Opening serial port {port} at {baudrate} baud...")
    try:
        ser = serial.Serial(port, baudrate=baudrate, timeout=1.0)
    except serial.SerialException as exc:
        print(f"[bridge] Could not open {port}: {exc}")
        print("[bridge] Tip: Close Arduino IDE Serial Monitor if it is open.")
        sys.exit(1)

    last_states: dict[str, str] = {}

    with ser:
        # ESP32 resets briefly when serial opens; wait and drain boot output
        time.sleep(2.0)
        while ser.in_waiting:
            boot_line = ser.readline().decode("utf-8", errors="replace").strip()
            if boot_line:
                print(f"[esp32] {boot_line}")

        print(f"[bridge] Syncing with VoxEdge backend at {backend_url} (Ctrl+C to stop)")
        while True:
            states = fetch_device_states(backend_url)
            if states is not None:
                for device_id, state in states.items():
                    if last_states.get(device_id) != state:
                        ack = send_to_esp32(ser, device_id, state)
                        print(f"[bridge] {device_id} -> {state} | esp32: {ack or '(no reply)'}")
                        last_states[device_id] = state
            time.sleep(POLL_INTERVAL_SECONDS)


def main() -> None:
    parser = argparse.ArgumentParser(description="VoxEdge ESP32 USB Serial Bridge")
    parser.add_argument("--port", default=None, help="COM port (e.g. COM3). Auto-detected if omitted.")
    parser.add_argument("--backend", default=DEFAULT_BACKEND_URL, help="VoxEdge backend URL")
    parser.add_argument("--baud", type=int, default=115200, help="Serial baud rate")
    args = parser.parse_args()

    port = args.port or detect_esp32_port()
    try:
        run_bridge(port=port, backend_url=args.backend, baudrate=args.baud)
    except KeyboardInterrupt:
        print("\n[bridge] Stopped.")


if __name__ == "__main__":
    main()
